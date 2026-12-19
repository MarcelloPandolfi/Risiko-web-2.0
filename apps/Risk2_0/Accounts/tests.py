"""Unit and integration tests for Accounts authentication, profile, and RFC 6238 TOTP 2FA."""

import base64
import hashlib
import time

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import include, path, reverse
from django.utils import timezone

from GameCore.models import GamePlayer, GameSession
from Lobby.models import Lobby

from .admin import UserProfileAdmin
from .models import (
    MatchResult,
    RankTier,
    UserProfile,
    ensure_rank_tiers_loaded,
    get_or_create_profile,
    record_match_results,
)
from .totp import (
    format_secret_for_display,
    generate_backup_codes,
    generate_secret,
    generate_totp,
    get_provisioning_uri,
    normalize_backup_code,
    verify_backup_code_hash,
    verify_totp,
    verify_totp_with_counter,
)

User = get_user_model()

# Minimal test URLconf so Accounts tests can run even before root urls.py is wired.
urlpatterns = [
    path('accounts/', include('Accounts.urls')),
    path('', lambda request: None, name='home'),
]


class TOTPUnitTests(TestCase):
    """Test pure-Python RFC 6238 TOTP & backup code helpers."""

    def test_rfc6238_sha1_test_vectors(self):
        # RFC 6238 Appendix B SHA1 test secret: ASCII "12345678901234567890"
        rfc_secret = base64.b32encode(b'12345678901234567890').decode('ascii')
        # Expected 8-digit vectors from RFC 6238 Table 1 (SHA1, step=30):
        # T=59 -> 94287082 (6-digit: 287082)
        # T=1111111109 -> 07081804 (6-digit: 081804)
        # T=1234567890 -> 89005924 (6-digit: 005924)
        self.assertEqual(generate_totp(rfc_secret, for_time=59, digits=8), '94287082')
        self.assertEqual(generate_totp(rfc_secret, for_time=59, digits=6), '287082')
        self.assertEqual(generate_totp(rfc_secret, for_time=1111111109, digits=8), '07081804')
        self.assertEqual(generate_totp(rfc_secret, for_time=1111111109, digits=6), '081804')
        self.assertEqual(generate_totp(rfc_secret, for_time=1234567890, digits=8), '89005924')
        self.assertEqual(generate_totp(rfc_secret, for_time=1234567890, digits=6), '005924')

    def test_generate_secret_and_format(self):
        secret = generate_secret()
        self.assertEqual(len(secret), 32)
        formatted = format_secret_for_display(secret)
        self.assertEqual(formatted.replace(' ', ''), secret)

    def test_verify_totp_window_and_invalid_inputs(self):
        secret = generate_secret()
        t0 = 1_700_000_000
        code_now = generate_totp(secret, for_time=t0)
        code_prev = generate_totp(secret, for_time=t0 - 30)
        code_next = generate_totp(secret, for_time=t0 + 30)
        code_far = generate_totp(secret, for_time=t0 + 120)

        self.assertTrue(verify_totp(secret, code_now, for_time=t0))
        self.assertTrue(verify_totp(secret, code_prev, for_time=t0, valid_window=1))
        self.assertTrue(verify_totp(secret, code_next, for_time=t0, valid_window=1))
        self.assertFalse(verify_totp(secret, code_far, for_time=t0, valid_window=1))
        self.assertFalse(verify_totp(secret, 'abcdef', for_time=t0))
        self.assertFalse(verify_totp(secret, '123', for_time=t0))
        self.assertFalse(verify_totp('', code_now, for_time=t0))

    def test_provisioning_uri(self):
        secret = 'JBSWY3DPEHPK3PXP'
        uri = get_provisioning_uri(secret, 'alice', issuer='Risk Web 2.0')
        self.assertTrue(uri.startswith('otpauth://totp/'))
        self.assertIn('secret=JBSWY3DPEHPK3PXP', uri)
        self.assertIn('issuer=Risk%20Web%202.0', uri)
        self.assertIn('digits=6', uri)
        self.assertIn('period=30', uri)

    def test_backup_codes_generation_and_verification(self):
        plain, hashed = generate_backup_codes(count=8)
        self.assertEqual(len(plain), 8)
        self.assertEqual(len(hashed), 8)
        self.assertEqual(len(set(plain)), 8)
        # Uses salted Django password hasher (contains '$')
        self.assertTrue(all('$' in h for h in hashed))
        # Match with or without dash, case-insensitive
        idx = verify_backup_code_hash(plain[0].lower().replace('-', ''), hashed)
        self.assertEqual(idx, 0)
        self.assertIsNone(verify_backup_code_hash('ZZZZ-ZZZZ', hashed))

    def test_backup_codes_legacy_sha256_fallback(self):
        legacy_code = 'ABCD-2345'
        legacy_hash = hashlib.sha256(
            normalize_backup_code(legacy_code).encode('utf-8')
        ).hexdigest()
        self.assertEqual(len(legacy_hash), 64)
        self.assertNotIn('$', legacy_hash)
        self.assertEqual(verify_backup_code_hash(legacy_code, [legacy_hash]), 0)
        self.assertIsNone(verify_backup_code_hash('WXYZ-9999', [legacy_hash]))

    def test_verify_totp_with_counter(self):
        secret = generate_secret()
        t0 = 1_700_000_000
        expected_counter = int(t0 // 30)
        code = generate_totp(secret, for_time=t0)
        ok, counter = verify_totp_with_counter(secret, code, for_time=t0)
        self.assertTrue(ok)
        self.assertEqual(counter, expected_counter)
        bad_ok, bad_counter = verify_totp_with_counter(secret, '000000', for_time=t0)
        self.assertFalse(bad_ok)
        self.assertIsNone(bad_counter)


@override_settings(
    LOGIN_URL='accounts:login',
    LOGIN_REDIRECT_URL='/accounts/profile/',
    LOGOUT_REDIRECT_URL='/accounts/login/',
)
class AccountsAuthAnd2FAViewTests(TestCase):
    """End-to-end tests for registration, login, profile, and 2FA flows."""

    def setUp(self):
        cache.clear()
        self.rank_recluta = RankTier.objects.create(
            nome_rango='Recluta',
            ordine_grado=1,
            min_lp=0,
            max_lp=99,
            badge_icon='rank_1_recluta.svg',
        )
        self.password = 'Str0ngPass!2026'
        self.user = User.objects.create_user(
            username='commander',
            email='commander@example.com',
            password=self.password,
        )

    def test_register_creates_user_and_profile_and_logs_in(self):
        response = self.client.post(
            reverse('accounts:register'),
            {
                'username': 'newplayer',
                'email': 'new@example.com',
                'password1': 'ValidPass!2026',
                'password2': 'ValidPass!2026',
            },
        )
        self.assertRedirects(response, reverse('accounts:profile'))
        created_user = User.objects.get(username='newplayer')
        profile = UserProfile.objects.get(user=created_user)
        self.assertEqual(profile.rank_tier, self.rank_recluta)
        self.assertFalse(profile.totp_enabled)

    def test_login_logout_without_2fa(self):
        response = self.client.post(
            reverse('accounts:login'),
            {'username': 'commander', 'password': self.password},
        )
        self.assertRedirects(response, reverse('accounts:profile'))

        profile_resp = self.client.get(reverse('accounts:profile'))
        self.assertEqual(profile_resp.status_code, 200)
        self.assertContains(profile_resp, 'commander')
        self.assertContains(profile_resp, 'Recluta')

        logout_resp = self.client.post(reverse('accounts:logout'))
        self.assertRedirects(logout_resp, reverse('accounts:login'))

        anon_profile = self.client.get(reverse('accounts:profile'))
        self.assertEqual(anon_profile.status_code, 302)

    def test_profile_update_and_leaderboard(self):
        self.client.login(username='commander', password=self.password)
        resp = self.client.post(
            reverse('accounts:profile'),
            {'email': 'updated@example.com', 'avatar_icon': 'avatar_general.png'},
        )
        self.assertRedirects(resp, reverse('accounts:profile'))
        self.user.refresh_from_db()
        profile = get_or_create_profile(self.user)
        self.assertEqual(self.user.email, 'updated@example.com')
        self.assertEqual(profile.avatar_icon, 'avatar_general.png')

        lb = self.client.get(reverse('accounts:leaderboard'))
        self.assertEqual(lb.status_code, 200)
        self.assertContains(lb, 'commander')

    def test_enable_2fa_and_totp_login_challenge(self):
        self.client.login(username='commander', password=self.password)

        # Step 1: GET setup page generates pending secret in session
        setup_get = self.client.get(reverse('accounts:setup_2fa'))
        self.assertEqual(setup_get.status_code, 200)
        pending_secret = self.client.session['pending_totp_secret']
        self.assertTrue(pending_secret)
        self.assertContains(setup_get, 'otpauth://totp/')

        # Step 2: Wrong code fails
        bad_post = self.client.post(reverse('accounts:setup_2fa'), {'code': '000000'})
        self.assertEqual(bad_post.status_code, 200)
        profile = get_or_create_profile(self.user)
        self.assertFalse(profile.totp_enabled)

        # Step 3: Valid TOTP code enables 2FA and returns 8 backup codes
        valid_code = generate_totp(pending_secret)
        good_post = self.client.post(reverse('accounts:setup_2fa'), {'code': valid_code})
        self.assertEqual(good_post.status_code, 200)
        backup_codes = good_post.context['backup_codes']
        self.assertEqual(len(backup_codes), 8)

        profile.refresh_from_db()
        self.assertTrue(profile.totp_enabled)
        self.assertEqual(profile.totp_secret, pending_secret)
        self.assertEqual(profile.remaining_backup_codes_count, 8)

        # Step 4: Logout and login again -> redirected to 2FA verify challenge
        self.client.post(reverse('accounts:logout'))
        login_resp = self.client.post(
            reverse('accounts:login'),
            {'username': 'commander', 'password': self.password},
        )
        self.assertRedirects(login_resp, reverse('accounts:verify_2fa'))
        # User is NOT authenticated yet
        self.assertNotIn('_auth_user_id', self.client.session)

        # Step 5: Wrong 2FA code stays on verify page
        bad_verify = self.client.post(reverse('accounts:verify_2fa'), {'code': '999999'})
        self.assertEqual(bad_verify.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)

        # Step 6: Valid TOTP code completes login
        verify_ok = self.client.post(
            reverse('accounts:verify_2fa'),
            {'code': generate_totp(profile.totp_secret)},
        )
        self.assertRedirects(verify_ok, reverse('accounts:profile'))
        self.assertEqual(str(self.client.session['_auth_user_id']), str(self.user.pk))

    def test_backup_code_single_use_and_regeneration(self):
        profile = get_or_create_profile(self.user)
        secret = generate_secret()
        backup_codes = profile.enable_2fa(secret)
        first_code = backup_codes[0]

        # Login with password -> 2FA challenge
        self.client.post(
            reverse('accounts:login'),
            {'username': 'commander', 'password': self.password},
        )
        # Complete 2FA using backup code
        resp = self.client.post(reverse('accounts:verify_2fa'), {'code': first_code})
        self.assertRedirects(resp, reverse('accounts:profile'))

        profile.refresh_from_db()
        self.assertEqual(profile.remaining_backup_codes_count, 7)

        # Same backup code cannot be reused
        self.client.post(reverse('accounts:logout'))
        self.client.post(
            reverse('accounts:login'),
            {'username': 'commander', 'password': self.password},
        )
        reuse_resp = self.client.post(reverse('accounts:verify_2fa'), {'code': first_code})
        self.assertEqual(reuse_resp.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)

        # Log in with second backup code and regenerate backup codes
        self.client.post(reverse('accounts:verify_2fa'), {'code': backup_codes[1]})
        regen_resp = self.client.post(
            reverse('accounts:backup_codes'),
            {'password': self.password},
        )
        self.assertEqual(regen_resp.status_code, 200)
        new_codes = regen_resp.context['backup_codes']
        self.assertEqual(len(new_codes), 8)
        profile.refresh_from_db()
        self.assertEqual(profile.remaining_backup_codes_count, 8)
        # Old unused code is now invalid
        self.assertFalse(profile.consume_backup_code(backup_codes[2]))

    def test_disable_2fa_requires_password_and_valid_code(self):
        profile = get_or_create_profile(self.user)
        secret = generate_secret()
        profile.enable_2fa(secret)

        self.client.login(username='commander', password=self.password)

        # Wrong password rejected
        bad_pw = self.client.post(
            reverse('accounts:disable_2fa'),
            {'password': 'WrongPassword!', 'code': generate_totp(secret)},
        )
        self.assertEqual(bad_pw.status_code, 200)
        profile.refresh_from_db()
        self.assertTrue(profile.totp_enabled)

        # Wrong TOTP code rejected
        bad_code = self.client.post(
            reverse('accounts:disable_2fa'),
            {'password': self.password, 'code': '000000'},
        )
        self.assertEqual(bad_code.status_code, 200)
        profile.refresh_from_db()
        self.assertTrue(profile.totp_enabled)

        # Correct password + valid TOTP disables 2FA
        ok_disable = self.client.post(
            reverse('accounts:disable_2fa'),
            {'password': self.password, 'code': generate_totp(secret)},
        )
        self.assertRedirects(ok_disable, reverse('accounts:profile'))
        profile.refresh_from_db()
        self.assertFalse(profile.totp_enabled)
        self.assertEqual(profile.totp_secret, '')
        self.assertEqual(profile.remaining_backup_codes_count, 0)

    def test_totp_replay_rejected_within_window(self):
        profile = get_or_create_profile(self.user)
        secret = generate_secret()
        profile.enable_2fa(secret)
        t0 = 1_700_000_100
        code = generate_totp(secret, for_time=t0)

        ok1, used_backup1 = profile.verify_2fa_code(code, for_time=t0)
        self.assertTrue(ok1)
        self.assertFalse(used_backup1)

        # Replaying the exact same TOTP code/counter must be rejected
        ok2, used_backup2 = profile.verify_2fa_code(code, for_time=t0)
        self.assertFalse(ok2)
        self.assertFalse(used_backup2)

        # Next 30s time step works normally
        next_code = generate_totp(secret, for_time=t0 + 30)
        ok3, used_backup3 = profile.verify_2fa_code(next_code, for_time=t0 + 30)
        self.assertTrue(ok3)
        self.assertFalse(used_backup3)

    def test_2fa_five_attempt_lockout(self):
        profile = get_or_create_profile(self.user)
        secret = generate_secret()
        profile.enable_2fa(secret)

        login_resp = self.client.post(
            reverse('accounts:login'),
            {'username': 'commander', 'password': self.password},
        )
        self.assertRedirects(login_resp, reverse('accounts:verify_2fa'))

        # First 4 invalid attempts stay on verify page
        for attempt in range(1, 5):
            resp = self.client.post(reverse('accounts:verify_2fa'), {'code': '000000'})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(self.client.session['pre_2fa_attempts'], attempt)

        # 5th failed attempt clears pre-2FA session and redirects to login
        fifth_resp = self.client.post(reverse('accounts:verify_2fa'), {'code': '000000'})
        self.assertRedirects(fifth_resp, reverse('accounts:login'))
        self.assertNotIn('pre_2fa_user_id', self.client.session)
        self.assertNotIn('pre_2fa_attempts', self.client.session)
        self.assertNotIn('pre_2fa_started_at', self.client.session)

    def test_2fa_ttl_expiry_clears_session(self):
        profile = get_or_create_profile(self.user)
        secret = generate_secret()
        profile.enable_2fa(secret)

        self.client.post(
            reverse('accounts:login'),
            {'username': 'commander', 'password': self.password},
        )
        # Backdate pre_2fa_started_at beyond the 300s TTL
        session = self.client.session
        session['pre_2fa_started_at'] = int(time.time()) - 305
        session.save()

        resp = self.client.post(
            reverse('accounts:verify_2fa'),
            {'code': generate_totp(secret)},
        )
        self.assertRedirects(resp, reverse('accounts:login'))
        self.assertNotIn('pre_2fa_user_id', self.client.session)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_admin_excludes_2fa_secrets(self):
        model_admin = UserProfileAdmin(UserProfile, AdminSite())
        self.assertIn('totp_secret', model_admin.exclude)
        self.assertIn('backup_codes_hashes', model_admin.exclude)


class RankTierBootstrapAndMatchResultsTests(TestCase):
    """Tests for auto-bootstrapping rank_tiers.json and recording end-of-match results."""

    def setUp(self):
        cache.clear()
        RankTier.objects.all().delete()
        self.u1 = User.objects.create_user(username='alice', password='Password!123')
        self.u2 = User.objects.create_user(username='bob', password='Password!123')
        self.u3 = User.objects.create_user(username='carol', password='Password!123')

    def _make_session(self, host, code):
        lobby = Lobby.objects.create(
            codice_entrata=code,
            nome_stanza=f'Stanza {code}',
            host=host,
            max_giocatori=4,
            stato=Lobby.Stato.CHIUSA,
        )
        return GameSession.objects.create(
            lobby=lobby,
            stato=GameSession.Stato.TERMINATA,
            ended_at=timezone.now(),
        )

    def test_ensure_rank_tiers_loaded_bootstraps_fixture(self):
        UserProfile.objects.update(rank_tier=None)
        RankTier.objects.all().delete()
        self.assertEqual(RankTier.objects.count(), 0)
        ensure_rank_tiers_loaded()
        self.assertEqual(RankTier.objects.count(), 8)

        # Also auto-bootstraps via UserProfile.sync_rank_tier()
        UserProfile.objects.update(rank_tier=None)
        RankTier.objects.all().delete()
        profile = get_or_create_profile(self.u1)
        tier = profile.sync_rank_tier()
        self.assertIsNotNone(tier)
        self.assertEqual(tier.nome_rango, 'Recluta')

    def test_record_match_results_1v_bots_half_lp_and_idempotency(self):
        session = self._make_session(self.u1, 'BOT001')
        p_human = GamePlayer.objects.create(
            session=session,
            user=self.u1,
            is_bot=False,
            colore_armata=GamePlayer.ColoreArmata.ROSSO,
            ordine_turno=1,
        )
        GamePlayer.objects.create(
            session=session,
            user=None,
            is_bot=True,
            bot_difficulty=GamePlayer.BotDifficulty.MEDIO,
            colore_armata=GamePlayer.ColoreArmata.BLU,
            ordine_turno=2,
        )
        session.winner = p_human
        session.save(update_fields=['winner'])

        results = record_match_results(session)
        self.assertEqual(len(results), 1)
        expected_delta = max(1, int(round(25 * 0.5)))  # 12
        self.assertEqual(results[0].esito, MatchResult.Esito.VITTORIA)
        self.assertEqual(results[0].delta_lp, expected_delta)

        profile = UserProfile.objects.get(user=self.u1)
        self.assertEqual(profile.lp_points, expected_delta)
        self.assertEqual(profile.wins, 1)
        self.assertEqual(profile.losses, 0)
        self.assertEqual(profile.matches_played, 1)
        self.assertEqual(profile.rank_tier.nome_rango, 'Recluta')

        # Idempotent on repeated call
        second = record_match_results(session)
        self.assertEqual(second, [])
        self.assertEqual(MatchResult.objects.filter(session=session).count(), 1)
        profile.refresh_from_db()
        self.assertEqual(profile.lp_points, expected_delta)
        self.assertEqual(profile.wins, 1)

    def test_record_match_results_multi_human_promotion_and_zero_floor(self):
        # Give alice 80 LP so a +31 win (25 + 3*2) promotes her to Caporale (>=100 LP)
        p_alice = get_or_create_profile(self.u1)
        p_alice.lp_points = 80
        p_alice.save(update_fields=['lp_points'])
        # Give bob 5 LP so a -15 loss floors at 0 LP
        p_bob = get_or_create_profile(self.u2)
        p_bob.lp_points = 5
        p_bob.save(update_fields=['lp_points'])
        # Give carol 120 LP so a -15 loss drops her to 105 LP
        p_carol = get_or_create_profile(self.u3)
        p_carol.lp_points = 120
        p_carol.save(update_fields=['lp_points'])

        session = self._make_session(self.u1, 'PVP001')
        gp1 = GamePlayer.objects.create(
            session=session,
            user=self.u1,
            is_bot=False,
            colore_armata=GamePlayer.ColoreArmata.ROSSO,
            ordine_turno=1,
        )
        GamePlayer.objects.create(
            session=session,
            user=self.u2,
            is_bot=False,
            colore_armata=GamePlayer.ColoreArmata.BLU,
            ordine_turno=2,
        )
        GamePlayer.objects.create(
            session=session,
            user=self.u3,
            is_bot=False,
            colore_armata=GamePlayer.ColoreArmata.VERDE,
            ordine_turno=3,
        )
        session.winner = gp1
        session.save(update_fields=['winner'])

        results = record_match_results(session)
        self.assertEqual(len(results), 3)

        p_alice.refresh_from_db()
        p_bob.refresh_from_db()
        p_carol.refresh_from_db()

        self.assertEqual(p_alice.lp_points, 111)  # 80 + (25 + 3*2)
        self.assertEqual(p_alice.wins, 1)
        self.assertEqual(p_alice.matches_played, 1)
        self.assertEqual(p_alice.rank_tier.nome_rango, 'Caporale')

        self.assertEqual(p_bob.lp_points, 0)  # max(0, 5 - 15)
        self.assertEqual(p_bob.losses, 1)
        self.assertEqual(p_bob.matches_played, 1)
        self.assertEqual(p_bob.rank_tier.nome_rango, 'Recluta')

        self.assertEqual(p_carol.lp_points, 105)  # 120 - 15
        self.assertEqual(p_carol.losses, 1)
        self.assertEqual(p_carol.rank_tier.nome_rango, 'Caporale')
