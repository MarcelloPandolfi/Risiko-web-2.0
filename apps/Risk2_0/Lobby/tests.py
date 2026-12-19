from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from GameCore.models import GameSession
from Lobby.models import Lobby, LobbyParticipant

User = get_user_model()


class LobbyViewsTestCase(TestCase):
    def setUp(self):
        self.host = User.objects.create_user(username='host_user', password='Password123!')
        self.guest = User.objects.create_user(username='guest_user', password='Password123!')
        self.other = User.objects.create_user(username='other_user', password='Password123!')

    def _create_lobby(self, max_giocatori=4, num_bot=1, nome='Stanza Test'):
        lobby = Lobby.objects.create(
            nome_stanza=nome,
            codice_entrata=Lobby.generate_join_code(),
            host=self.host,
            max_giocatori=max_giocatori,
            num_bot=num_bot,
            modalita=Lobby.Modalita.CONQUISTA_TUTTO,
            stato=Lobby.Stato.IN_ATTESA,
        )
        LobbyParticipant.objects.create(
            lobby=lobby,
            user=self.host,
            is_bot=False,
            colore_armata=LobbyParticipant.ColoreArmata.ROSSO,
            is_ready=True,
        )
        for _ in range(num_bot):
            LobbyParticipant.objects.create(
                lobby=lobby,
                user=None,
                is_bot=True,
                bot_difficulty=LobbyParticipant.BotDifficulty.MEDIO,
                colore_armata=lobby.next_available_color(),
                is_ready=True,
            )
        lobby.refresh_status()
        return lobby

    def test_home_page_lists_open_lobbies_and_filters_by_query(self):
        l1 = self._create_lobby(nome='Europa Clash')
        l2 = self._create_lobby(nome='Asia Royale')
        l3 = self._create_lobby(nome='Stanza Chiusa')
        l3.stato = Lobby.Stato.CHIUSA
        l3.save(update_fields=['stato'])

        resp = self.client.get(reverse('lobby:home'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, l1.nome_stanza)
        self.assertContains(resp, l2.nome_stanza)
        self.assertNotContains(resp, l3.nome_stanza)

        resp_filtered = self.client.get(reverse('lobby:home'), {'q': 'Europa'})
        self.assertEqual(resp_filtered.status_code, 200)
        self.assertContains(resp_filtered, 'Europa Clash')
        self.assertNotContains(resp_filtered, 'Asia Royale')

    def test_create_lobby_requires_login(self):
        resp = self.client.get(reverse('lobby:create'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/accounts/login/', resp.url)

    def test_create_lobby_creates_host_and_bots(self):
        self.client.force_login(self.host)
        resp = self.client.post(
            reverse('lobby:create'),
            {
                'nome_stanza': 'Nuova Battaglia',
                'modalita': Lobby.Modalita.CONQUISTA_TUTTO,
                'max_giocatori': 4,
                'num_bot': 2,
                'bot_difficulty': LobbyParticipant.BotDifficulty.DIFFICILE,
                'colore_armata': LobbyParticipant.ColoreArmata.BLU,
            },
        )
        self.assertEqual(resp.status_code, 302)
        lobby = Lobby.objects.get(nome_stanza='Nuova Battaglia')
        self.assertEqual(lobby.host, self.host)
        self.assertEqual(lobby.participants.count(), 3)
        self.assertEqual(lobby.participants.filter(is_bot=True).count(), 2)
        self.assertEqual(lobby.participants.filter(is_bot=False).count(), 1)
        colors = list(lobby.participants.values_list('colore_armata', flat=True))
        self.assertEqual(len(colors), len(set(colors)))
        self.assertIn(LobbyParticipant.ColoreArmata.BLU, colors)

    def test_create_lobby_rejects_bots_ge_max_players(self):
        self.client.force_login(self.host)
        resp = self.client.post(
            reverse('lobby:create'),
            {
                'nome_stanza': 'Invalid Bot Count',
                'modalita': Lobby.Modalita.CONQUISTA_TUTTO,
                'max_giocatori': 2,
                'num_bot': 2,
                'bot_difficulty': LobbyParticipant.BotDifficulty.MEDIO,
                'colore_armata': LobbyParticipant.ColoreArmata.ROSSO,
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Lobby.objects.filter(nome_stanza='Invalid Bot Count').exists())

    def test_join_lobby_and_join_by_code(self):
        lobby = self._create_lobby(max_giocatori=3, num_bot=1)
        self.client.force_login(self.guest)

        resp = self.client.post(reverse('lobby:join', kwargs={'lobby_id': lobby.id}))
        self.assertEqual(resp.status_code, 302)
        lobby.refresh_from_db()
        self.assertEqual(lobby.participants.count(), 3)
        self.assertEqual(lobby.stato, Lobby.Stato.PIENA)
        self.assertTrue(lobby.participants.filter(user=self.guest).exists())

        # Full lobby rejects third human
        self.client.force_login(self.other)
        resp2 = self.client.post(reverse('lobby:join', kwargs={'lobby_id': lobby.id}))
        self.assertEqual(resp2.status_code, 302)
        self.assertFalse(lobby.participants.filter(user=self.other).exists())

        # Join by code on an open lobby
        lobby2 = self._create_lobby(max_giocatori=4, num_bot=0, nome='Via Codice')
        resp3 = self.client.post(
            reverse('lobby:join_by_code'),
            {'codice_entrata': lobby2.codice_entrata.lower()},
        )
        self.assertEqual(resp3.status_code, 302)
        self.assertTrue(lobby2.participants.filter(user=self.other).exists())

    def test_leave_lobby_transfers_host_or_closes_empty_lobby(self):
        lobby = self._create_lobby(max_giocatori=4, num_bot=1)
        LobbyParticipant.objects.create(
            lobby=lobby,
            user=self.guest,
            is_bot=False,
            colore_armata=lobby.next_available_color(),
        )
        self.client.force_login(self.host)
        resp = self.client.post(reverse('lobby:leave', kwargs={'lobby_id': lobby.id}))
        self.assertEqual(resp.status_code, 302)
        lobby.refresh_from_db()
        self.assertEqual(lobby.host, self.guest)
        self.assertEqual(lobby.stato, Lobby.Stato.IN_ATTESA)

        # Last human leaves -> lobby closes
        self.client.force_login(self.guest)
        resp2 = self.client.post(reverse('lobby:leave', kwargs={'lobby_id': lobby.id}))
        self.assertEqual(resp2.status_code, 302)
        lobby.refresh_from_db()
        self.assertEqual(lobby.stato, Lobby.Stato.CHIUSA)

    def test_add_and_remove_bot_host_only(self):
        lobby = self._create_lobby(max_giocatori=3, num_bot=0)

        # Non-host cannot add bot
        self.client.force_login(self.guest)
        self.client.post(
            reverse('lobby:add_bot', kwargs={'lobby_id': lobby.id}),
            {'bot_difficulty': LobbyParticipant.BotDifficulty.FACILE},
        )
        self.assertEqual(lobby.participants.filter(is_bot=True).count(), 0)

        # Host adds bot
        self.client.force_login(self.host)
        self.client.post(
            reverse('lobby:add_bot', kwargs={'lobby_id': lobby.id}),
            {'bot_difficulty': LobbyParticipant.BotDifficulty.DIFFICILE},
        )
        lobby.refresh_from_db()
        self.assertEqual(lobby.participants.filter(is_bot=True).count(), 1)
        self.assertEqual(lobby.num_bot, 1)

        bot = lobby.participants.filter(is_bot=True).first()
        self.client.post(
            reverse('lobby:remove_bot', kwargs={'lobby_id': lobby.id, 'participant_id': bot.id})
        )
        lobby.refresh_from_db()
        self.assertEqual(lobby.participants.filter(is_bot=True).count(), 0)
        self.assertEqual(lobby.num_bot, 0)

    def test_toggle_ready_and_change_color(self):
        lobby = self._create_lobby(max_giocatori=4, num_bot=0)
        self.client.force_login(self.host)

        # Toggle ready (starts True -> False)
        self.client.post(reverse('lobby:ready', kwargs={'lobby_id': lobby.id}))
        p = lobby.participants.get(user=self.host)
        self.assertFalse(p.is_ready)

        # Change color to VERDE
        self.client.post(
            reverse('lobby:ready', kwargs={'lobby_id': lobby.id}),
            {'colore_armata': LobbyParticipant.ColoreArmata.VERDE},
        )
        p.refresh_from_db()
        self.assertEqual(p.colore_armata, LobbyParticipant.ColoreArmata.VERDE)

    def test_start_match_permission_and_min_players(self):
        lobby = self._create_lobby(max_giocatori=4, num_bot=0)
        self.client.force_login(self.host)
        resp = self.client.post(reverse('lobby:start', kwargs={'lobby_id': lobby.id}))
        self.assertEqual(resp.status_code, 302)
        lobby.refresh_from_db()
        self.assertEqual(lobby.stato, Lobby.Stato.IN_ATTESA)

    def test_start_match_calls_game_service_and_redirects(self):
        lobby = self._create_lobby(max_giocatori=3, num_bot=2)
        self.client.force_login(self.host)

        resp = self.client.post(reverse('lobby:start', kwargs={'lobby_id': lobby.id}))
        self.assertEqual(resp.status_code, 302)
        lobby.refresh_from_db()
        self.assertEqual(lobby.stato, Lobby.Stato.IN_CORSO)

        session = GameSession.objects.get(lobby=lobby)
        expected_url = reverse('gamecore:match_board', kwargs={'session_id': session.id})
        self.assertEqual(resp.url, expected_url)
        self.assertEqual(session.players.count(), 3)
        self.assertEqual(session.territory_states.count(), 42)

    def test_quick_demo_match_creates_lobby_and_redirects(self):
        self.client.force_login(self.host)
        resp = self.client.post(
            reverse('lobby:quick_demo'),
            {
                'num_bot': 2,
                'bot_difficulty': LobbyParticipant.BotDifficulty.MEDIO,
                'modalita': Lobby.Modalita.CONQUISTA_TUTTO,
            },
        )
        self.assertEqual(resp.status_code, 302)
        lobby = Lobby.objects.filter(host=self.host).first()
        self.assertIsNotNone(lobby)
        self.assertEqual(lobby.stato, Lobby.Stato.IN_CORSO)
        self.assertEqual(lobby.participants.count(), 3)
        self.assertEqual(lobby.participants.filter(is_bot=True).count(), 2)

        session = GameSession.objects.get(lobby=lobby)
        expected_url = reverse('gamecore:match_board', kwargs={'session_id': session.id})
        self.assertEqual(resp.url, expected_url)
        self.assertEqual(session.territory_states.count(), 42)

    def test_start_match_blocked_when_human_guest_not_ready_and_succeeds_when_ready(self):
        lobby = self._create_lobby(max_giocatori=4, num_bot=0)

        # Guest joins (starts with is_ready=False)
        self.client.force_login(self.guest)
        self.client.post(reverse('lobby:join', kwargs={'lobby_id': lobby.id}))
        self.assertFalse(lobby.can_start())

        # Host attempts to start while guest is not ready -> blocked with specific message
        self.client.force_login(self.host)
        resp = self.client.post(reverse('lobby:start', kwargs={'lobby_id': lobby.id}))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse('lobby:detail', kwargs={'lobby_id': lobby.id}))
        lobby.refresh_from_db()
        self.assertEqual(lobby.stato, Lobby.Stato.IN_ATTESA)
        msgs = [str(m) for m in get_messages(resp.wsgi_request)]
        self.assertTrue(any('Pronti' in m for m in msgs))

        # Guest toggles ready -> True
        self.client.force_login(self.guest)
        self.client.post(reverse('lobby:ready', kwargs={'lobby_id': lobby.id}))
        self.assertTrue(lobby.can_start())

        # Host starts match -> succeeds
        self.client.force_login(self.host)
        resp2 = self.client.post(reverse('lobby:start', kwargs={'lobby_id': lobby.id}))
        self.assertEqual(resp2.status_code, 302)
        lobby.refresh_from_db()
        self.assertEqual(lobby.stato, Lobby.Stato.IN_CORSO)
        session = GameSession.objects.get(lobby=lobby)
        self.assertEqual(resp2.url, reverse('gamecore:match_board', kwargs={'session_id': session.id}))

    def test_color_collision_and_integrity_error_handled_cleanly(self):
        lobby = self._create_lobby(max_giocatori=4, num_bot=0)
        self.client.force_login(self.guest)
        self.client.post(reverse('lobby:join', kwargs={'lobby_id': lobby.id}))
        guest_part = lobby.participants.get(user=self.guest)
        original_color = guest_part.colore_armata

        # Attempt to take host's ROSSO color -> rejected cleanly without 500
        resp = self.client.post(
            reverse('lobby:ready', kwargs={'lobby_id': lobby.id}),
            {'colore_armata': LobbyParticipant.ColoreArmata.ROSSO},
        )
        self.assertEqual(resp.status_code, 302)
        guest_part.refresh_from_db()
        self.assertEqual(guest_part.colore_armata, original_color)
        msgs = [str(m) for m in get_messages(resp.wsgi_request)]
        self.assertTrue(any('gia occupato' in m for m in msgs))

        # Simulate concurrent IntegrityError during color save -> caught cleanly with redirect
        with patch.object(LobbyParticipant, 'save', side_effect=IntegrityError('unique constraint')):
            resp2 = self.client.post(
                reverse('lobby:ready', kwargs={'lobby_id': lobby.id}),
                {'colore_armata': LobbyParticipant.ColoreArmata.VIOLA},
            )
        self.assertEqual(resp2.status_code, 302)
        self.assertEqual(resp2.url, reverse('lobby:detail', kwargs={'lobby_id': lobby.id}))
        msgs2 = [str(m) for m in get_messages(resp2.wsgi_request)]
        self.assertTrue(any('gia occupato' in m for m in msgs2))

    def test_dead_scaffold_template_removed(self):
        dead_template = Path(settings.BASE_DIR) / 'Lobby' / 'templates' / 'test.html'
        self.assertFalse(dead_template.exists())
