import random
from collections import deque
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from Accounts.models import MatchResult
from GameCore.domain.ai_bot import AIBotHeuristic
from GameCore.domain.game_service import GameService
from GameCore.domain.strategies import AGGRESSIVE_PROFILE, BALANCED_PROFILE, DEFENSIVE_PROFILE
from GameCore.models import ChatMessage, GameSession, TerritoryState
from Lobby.models import Lobby, LobbyParticipant


class FullMultiplayerMatchSimulationTests(TestCase):
    """End-to-end 4-player match simulations driven purely via Django HTTP endpoints."""

    @staticmethod
    def _register_and_login(username: str, email: str, password: str = 'SimPass123!') -> tuple[Client, User]:
        client = Client()
        resp = client.post(
            reverse('accounts:register'),
            {
                'username': username,
                'email': email,
                'password1': password,
                'password2': password,
            },
        )
        assert resp.status_code == 302, f'Register failed for {username}: {resp.status_code}'
        user = User.objects.get(username=username)
        return client, user

    @staticmethod
    def _mission_target_codes(domain_session, domain_player) -> set[str]:
        """Compute enemy territory codes that directly advance the player's SecretMission (or world domination)."""
        board = domain_session.board
        mission = domain_player.secret_mission
        if mission is None:
            return {
                code
                for code, ts in board.territory_states.items()
                if ts.owner is None or ts.owner.id != domain_player.id
            }

        params = mission.parametri_json or {}
        tipo = mission.tipo_obiettivo

        if tipo == 'CONQUISTA_CONTINENTI':
            req = list(params.get('continents', []))
            extra = int(params.get('extra_continents', 0))
            if extra > 0:
                candidates = [
                    (len(c.territory_codes), cname)
                    for cname, c in board.continents.items()
                    if cname not in req
                ]
                candidates.sort()
                for _, cname in candidates[:extra]:
                    req.append(cname)
            targets = {
                code
                for cname in req
                if cname in board.continents
                for code in board.continents[cname].territory_codes
                if board.territory_states[code].owner is None
                or board.territory_states[code].owner.id != domain_player.id
            }
            if targets:
                return targets

        elif tipo == 'DISTRUGGI_ARMATA':
            t_color = params.get('target_color')
            targets = {
                code
                for code, ts in board.territory_states.items()
                if ts.owner is not None
                and ts.owner.id != domain_player.id
                and ts.owner.color_armata == t_color
            }
            if targets:
                return targets

        return {
            code
            for code, ts in board.territory_states.items()
            if ts.owner is None or ts.owner.id != domain_player.id
        }

    @staticmethod
    def _bfs_distance_to_targets(board, start_code: str, target_codes: set[str]) -> int:
        if start_code in target_codes:
            return 0
        visited = {start_code}
        q = deque([(start_code, 0)])
        while q:
            code, dist = q.popleft()
            for nbr in board.territory_states[code].territory.adjacencies:
                if nbr in target_codes:
                    return dist + 1
                if nbr not in visited:
                    visited.add(nbr)
                    q.append((nbr, dist + 1))
        return 99

    @classmethod
    def _drive_human_turn_via_http(
        cls,
        client: Client,
        session: GameSession,
        profile,
        rng: random.Random,
        stats: dict,
        blitz_lead: bool = False,
    ) -> None:
        """Play one complete human turn purely through HTTP POST endpoints."""
        svc = GameService(rng=rng)
        bot = AIBotHeuristic(profile=profile, rng=rng)
        max_steps = 120

        for _ in range(max_steps):
            session.refresh_from_db()
            if session.stato == GameSession.Stato.TERMINATA:
                return
            active = session.turno_corrente_player
            if active is None or active.is_bot:
                return

            domain_session, _, _ = svc._load_domain_session(session)
            domain_player = domain_session.active_player
            if domain_player is None or domain_player.id != active.id:
                return

            if session.fase_turno == GameSession.FaseTurno.RINFORZO:
                # Trade any valid card set if holding >=5 or if blitz_lead has a set
                valid_sets = svc.engine.get_valid_card_sets(domain_player)
                if valid_sets and (svc.engine.must_trade_cards(domain_player) or blitz_lead):
                    best_set = max(valid_sets, key=lambda cards: svc.engine.calculate_card_bonus(cards))
                    resp = client.post(
                        reverse('gamecore:trade_cards', kwargs={'session_id': session.id}),
                        {'card_ids': [c.id for c in best_set]},
                    )
                    assert resp.status_code == 302
                    stats['card_trades'] += 1
                    continue

                if active.armate_riserva > 0:
                    owned = sorted(
                        domain_session.board.get_player_territories(domain_player.id),
                        key=lambda ts: ts.territory.code,
                    )
                    frontiers = [
                        ts for ts in owned if bot.enemy_neighbors(domain_session, ts, domain_player)
                    ]
                    if blitz_lead and frontiers:
                        mission = domain_player.secret_mission
                        params = (mission.parametri_json or {}) if mission else {}
                        # For M_18_TERR_2, top up 1-troop owned territories to 2 when close to goal
                        if (
                            mission is not None
                            and mission.tipo_obiettivo == 'CONQUISTA_TERRITORI'
                            and int(params.get('min_troops_per_territory', 1)) >= 2
                            and len(owned) >= int(params.get('min_territories', 18))
                        ):
                            one_troop = [ts for ts in owned if ts.armate_presenti < 2]
                            if one_troop:
                                resp = client.post(
                                    reverse('gamecore:reinforce', kwargs={'session_id': session.id}),
                                    {'territory_code': one_troop[0].territory.code, 'amount': 1},
                                )
                                assert resp.status_code == 302
                                continue

                        target_codes = cls._mission_target_codes(domain_session, domain_player)
                        best_ts = max(
                            frontiers,
                            key=lambda ts: (
                                -cls._bfs_distance_to_targets(domain_session.board, ts.territory.code, target_codes),
                                ts.armate_presenti,
                            ),
                        )
                        target_code = best_ts.territory.code
                    else:
                        cmd = bot.choose_deploy(domain_session, domain_player)
                        if cmd.action_type == 'play_cards':
                            resp = client.post(
                                reverse('gamecore:trade_cards', kwargs={'session_id': session.id}),
                                {'card_ids': cmd.payload['card_ids']},
                            )
                            assert resp.status_code == 302
                            stats['card_trades'] += 1
                            continue
                        if cmd.action_type != 'deploy_troops':
                            resp = client.post(
                                reverse('gamecore:end_phase', kwargs={'session_id': session.id}),
                                {'action': 'end_phase'},
                            )
                            assert resp.status_code == 302
                            continue
                        target_code = cmd.payload['territory_code']

                    resp = client.post(
                        reverse('gamecore:reinforce', kwargs={'session_id': session.id}),
                        {
                            'territory_code': target_code,
                            'amount': active.armate_riserva,
                        },
                    )
                    assert resp.status_code == 302
                    continue

                resp = client.post(
                    reverse('gamecore:end_phase', kwargs={'session_id': session.id}),
                    {'action': 'end_phase'},
                )
                assert resp.status_code == 302
                continue

            if session.fase_turno == GameSession.FaseTurno.ATTACCO:
                if blitz_lead:
                    legal = sorted(
                        svc.engine.get_legal_attacks(domain_session, domain_player),
                        key=lambda item: (item[0].territory.code, item[1].territory.code),
                    )
                    target_codes = cls._mission_target_codes(domain_session, domain_player)
                    mission = domain_player.secret_mission
                    needs_2_troops = (
                        mission is not None
                        and mission.tipo_obiettivo == 'CONQUISTA_TERRITORI'
                        and int((mission.parametri_json or {}).get('min_troops_per_territory', 1)) >= 2
                    )
                    best_attack = None
                    best_score = (-999, -999.0)
                    for src, dst, max_dice in legal:
                        ratio = (src.armate_presenti - 1) / max(1, dst.armate_presenti)
                        if src.armate_presenti < 3 or ratio < 1.35:
                            continue
                        is_mission = 1 if dst.territory.code in target_codes else 0
                        dist = cls._bfs_distance_to_targets(
                            domain_session.board, dst.territory.code, target_codes
                        )
                        score = (is_mission, -dist + ratio - 0.1 * dst.armate_presenti)
                        if score > best_score:
                            best_score = score
                            best_attack = (src, dst, max_dice)

                    if best_attack is not None:
                        src, dst, max_dice = best_attack
                        keep_behind = 2 if (needs_2_troops and src.armate_presenti >= max_dice + 2) else 1
                        move_troops = max(max_dice, src.armate_presenti - keep_behind)
                        prev_owner_id = TerritoryState.objects.get(
                            session=session,
                            territory__codice_svg=dst.territory.code,
                        ).owner_player_id
                        resp = client.post(
                            reverse('gamecore:attack', kwargs={'session_id': session.id}),
                            {
                                'from_code': src.territory.code,
                                'to_code': dst.territory.code,
                                'num_dice': max_dice,
                                'move_troops': move_troops,
                            },
                        )
                        assert resp.status_code == 302
                        stats['attacks'] += 1
                        new_owner_id = TerritoryState.objects.get(
                            session=session,
                            territory__codice_svg=dst.territory.code,
                        ).owner_player_id
                        if new_owner_id != prev_owner_id:
                            stats['conquests'] += 1
                        continue
                else:
                    cmd = bot.choose_attack(domain_session, domain_player)
                    if cmd.action_type == 'attack':
                        from_code = cmd.payload['from_territory']
                        to_code = cmd.payload['to_territory']
                        prev_owner_id = TerritoryState.objects.get(
                            session=session,
                            territory__codice_svg=to_code,
                        ).owner_player_id
                        resp = client.post(
                            reverse('gamecore:attack', kwargs={'session_id': session.id}),
                            {
                                'from_code': from_code,
                                'to_code': to_code,
                                'num_dice': cmd.payload['dice_count'],
                                'move_troops': cmd.payload.get('move_troops', ''),
                            },
                        )
                        assert resp.status_code == 302
                        stats['attacks'] += 1
                        new_owner_id = TerritoryState.objects.get(
                            session=session,
                            territory__codice_svg=to_code,
                        ).owner_player_id
                        if new_owner_id != prev_owner_id:
                            stats['conquests'] += 1
                        continue

                resp = client.post(
                    reverse('gamecore:end_phase', kwargs={'session_id': session.id}),
                    {'action': 'end_phase'},
                )
                assert resp.status_code == 302
                continue

            if session.fase_turno == GameSession.FaseTurno.SPOSTAMENTO:
                if blitz_lead:
                    legal_f = svc.engine.get_legal_fortifies(domain_session, domain_player)
                    # Consolidate interior stacks onto border territories
                    interior_moves = [
                        (src, dst, max_m)
                        for src, dst, max_m in legal_f
                        if not bot.enemy_neighbors(domain_session, src, domain_player)
                        and bot.enemy_neighbors(domain_session, dst, domain_player)
                    ]
                    if interior_moves:
                        src, dst, max_m = max(interior_moves, key=lambda x: x[2])
                        resp = client.post(
                            reverse('gamecore:fortify', kwargs={'session_id': session.id}),
                            {
                                'from_code': src.territory.code,
                                'to_code': dst.territory.code,
                                'amount': max_m,
                            },
                        )
                        assert resp.status_code == 302
                        return
                else:
                    cmd = bot.choose_fortify(domain_session, domain_player)
                    if cmd.action_type == 'fortify':
                        resp = client.post(
                            reverse('gamecore:fortify', kwargs={'session_id': session.id}),
                            {
                                'from_code': cmd.payload['from_territory'],
                                'to_code': cmd.payload['to_territory'],
                                'amount': cmd.payload['count'],
                            },
                        )
                        assert resp.status_code == 302
                        return

                resp = client.post(
                    reverse('gamecore:end_phase', kwargs={'session_id': session.id}),
                    {'action': 'end_phase'},
                )
                assert resp.status_code == 302
                return

    def test_simulation_1_conquista_tutto_3_humans_1_hard_bot(self):
        """Full CONQUISTA_TUTTO match via HTTP clients: alice, bob, carol + 1 DIFFICILE bot."""
        shared_rng = random.Random(2026)

        with patch('GameCore.domain.game_service.random.Random', side_effect=lambda *a, **kw: shared_rng):
            alice_c, alice = self._register_and_login('alice', 'alice@example.com')
            bob_c, bob = self._register_and_login('bob', 'bob@example.com')
            carol_c, carol = self._register_and_login('carol', 'carol@example.com')
            dave_c, _dave = self._register_and_login('dave', 'dave@example.com')
            anon_c = Client()

            # Alice creates CONQUISTA_TUTTO lobby with 1 DIFFICILE bot
            resp = alice_c.post(
                reverse('lobby:create'),
                {
                    'nome_stanza': 'Sim1 Conquista Tutto',
                    'modalita': Lobby.Modalita.CONQUISTA_TUTTO,
                    'max_giocatori': 4,
                    'num_bot': 1,
                    'bot_difficulty': LobbyParticipant.BotDifficulty.DIFFICILE,
                    'colore_armata': LobbyParticipant.ColoreArmata.ROSSO,
                },
            )
            self.assertEqual(resp.status_code, 302)
            lobby = Lobby.objects.get(nome_stanza='Sim1 Conquista Tutto')

            # Bob joins directly; Carol joins by code
            self.assertEqual(
                bob_c.post(reverse('lobby:join', kwargs={'lobby_id': lobby.id})).status_code,
                302,
            )
            self.assertEqual(
                carol_c.post(reverse('lobby:join_by_code'), {'codice_entrata': lobby.codice_entrata}).status_code,
                302,
            )

            # Cannot start while Bob/Carol have is_ready=False
            lobby.refresh_from_db()
            self.assertFalse(lobby.can_start())
            blocked_start = alice_c.post(reverse('lobby:start', kwargs={'lobby_id': lobby.id}))
            self.assertEqual(blocked_start.status_code, 302)
            self.assertFalse(GameSession.objects.filter(lobby=lobby).exists())

            # Bob & Carol pick distinct colors and toggle ready
            bob_c.post(
                reverse('lobby:ready', kwargs={'lobby_id': lobby.id}),
                {'colore_armata': LobbyParticipant.ColoreArmata.BLU},
            )
            bob_c.post(reverse('lobby:ready', kwargs={'lobby_id': lobby.id}))
            carol_c.post(
                reverse('lobby:ready', kwargs={'lobby_id': lobby.id}),
                {'colore_armata': LobbyParticipant.ColoreArmata.VERDE},
            )
            carol_c.post(reverse('lobby:ready', kwargs={'lobby_id': lobby.id}))

            lobby.refresh_from_db()
            self.assertTrue(lobby.can_start())

            start_resp = alice_c.post(reverse('lobby:start', kwargs={'lobby_id': lobby.id}))
            self.assertEqual(start_resp.status_code, 302)
            session = GameSession.objects.get(lobby=lobby)

            # Board renders HTTP 200 with all 42 SVG territories
            board_url = reverse('gamecore:match_board', kwargs={'session_id': session.id})
            board_resp = alice_c.get(board_url)
            self.assertEqual(board_resp.status_code, 200)
            board_html = board_resp.content.decode('utf-8')
            for ts in TerritoryState.objects.filter(session=session).select_related('territory'):
                self.assertIn(f'data-territory="{ts.territory.codice_svg}"', board_html)

            # Chat & authorization checks (outsider 403, anonymous 302)
            self.assertEqual(
                alice_c.post(reverse('gamecore:chat', kwargs={'session_id': session.id}), {'testo': 'Buona partita!'}).status_code,
                302,
            )
            self.assertEqual(
                bob_c.post(reverse('gamecore:chat', kwargs={'session_id': session.id}), {'testo': 'In bocca al lupo!'}).status_code,
                302,
            )
            self.assertEqual(
                dave_c.post(reverse('gamecore:chat', kwargs={'session_id': session.id}), {'testo': 'Intruso'}).status_code,
                403,
            )
            self.assertEqual(
                dave_c.post(reverse('gamecore:run_ai', kwargs={'session_id': session.id}), {'mode': 'single'}).status_code,
                403,
            )
            self.assertEqual(
                anon_c.post(reverse('gamecore:chat', kwargs={'session_id': session.id}), {'testo': 'Anon'}).status_code,
                302,
            )
            self.assertEqual(
                anon_c.post(reverse('gamecore:run_ai', kwargs={'session_id': session.id}), {'mode': 'single'}).status_code,
                302,
            )

            clients_by_user_id = {
                alice.id: (alice_c, AGGRESSIVE_PROFILE, True),
                bob.id: (bob_c, BALANCED_PROFILE, False),
                carol.id: (carol_c, BALANCED_PROFILE, False),
            }
            stats = {'attacks': 0, 'conquests': 0, 'card_trades': 0}

            for _ in range(260):
                session.refresh_from_db()
                if session.stato == GameSession.Stato.TERMINATA:
                    break
                active = session.turno_corrente_player
                self.assertIsNotNone(active)
                if active.is_bot:
                    resp = alice_c.post(
                        reverse('gamecore:run_ai', kwargs={'session_id': session.id}),
                        {'mode': 'single'},
                    )
                    self.assertEqual(resp.status_code, 302)
                else:
                    c, prof, blitz = clients_by_user_id[active.user_id]
                    self._drive_human_turn_via_http(c, session, prof, shared_rng, stats, blitz_lead=blitz)

            session.refresh_from_db()
            lobby.refresh_from_db()
            self.assertEqual(session.stato, GameSession.Stato.TERMINATA)
            self.assertIsNotNone(session.winner)
            self.assertEqual(lobby.stato, Lobby.Stato.CHIUSA)
            self.assertEqual(
                TerritoryState.objects.filter(session=session, owner_player=session.winner).count(),
                42,
            )

            # Verify MatchResult & UserProfile stats for all 3 humans
            for human_user in (alice, bob, carol):
                mr = MatchResult.objects.get(session=session, user=human_user)
                human_user.profile.refresh_from_db()
                self.assertEqual(human_user.profile.matches_played, 1)
                self.assertIsNotNone(human_user.profile.rank_tier)
                if not session.winner.is_bot and session.winner.user_id == human_user.id:
                    self.assertEqual(mr.esito, MatchResult.Esito.VITTORIA)
                    self.assertEqual(mr.delta_lp, 31)  # 25 + 3*2 human opponents
                else:
                    self.assertEqual(mr.esito, MatchResult.Esito.SCONFITTA)
                    self.assertEqual(mr.delta_lp, -15)
                    self.assertEqual(human_user.profile.lp_points, 0)

            self.assertEqual(alice_c.get(reverse('accounts:leaderboard')).status_code, 200)
            victory_html = alice_c.get(board_url).content.decode('utf-8')
            self.assertIn('Partita Terminata', victory_html)
            chat_count = ChatMessage.objects.filter(session=session).count()
            self.assertEqual(chat_count, 2)

            print(
                f"[SIM1 CONQUISTA_TUTTO] winner={session.winner}, turns={session.numero_turno}, "
                f"attacks={stats['attacks']}, conquests={stats['conquests']}, "
                f"card_trades={stats['card_trades']}, chats={chat_count}, "
                f"alice_lp={User.objects.get(pk=alice.pk).profile.lp_points}"
            )

    def test_simulation_2_missione_segreta_4_humans(self):
        """Full MISSIONE_SEGRETA match via 4 impersonated HTTP clients (p1..p4, 0 bots)."""
        shared_rng = random.Random(777)

        with patch('GameCore.domain.game_service.random.Random', side_effect=lambda *a, **kw: shared_rng):
            p1_c, p1 = self._register_and_login('p1', 'p1@example.com')
            p2_c, p2 = self._register_and_login('p2', 'p2@example.com')
            p3_c, p3 = self._register_and_login('p3', 'p3@example.com')
            p4_c, p4 = self._register_and_login('p4', 'p4@example.com')

            resp = p1_c.post(
                reverse('lobby:create'),
                {
                    'nome_stanza': 'Sim2 Missione Segreta',
                    'modalita': Lobby.Modalita.MISSIONE_SEGRETA,
                    'max_giocatori': 4,
                    'num_bot': 0,
                    'bot_difficulty': LobbyParticipant.BotDifficulty.MEDIO,
                    'colore_armata': LobbyParticipant.ColoreArmata.ROSSO,
                },
            )
            self.assertEqual(resp.status_code, 302)
            lobby = Lobby.objects.get(nome_stanza='Sim2 Missione Segreta')

            for c, color in [
                (p2_c, LobbyParticipant.ColoreArmata.BLU),
                (p3_c, LobbyParticipant.ColoreArmata.VERDE),
                (p4_c, LobbyParticipant.ColoreArmata.GIALLO),
            ]:
                self.assertEqual(
                    c.post(reverse('lobby:join', kwargs={'lobby_id': lobby.id})).status_code,
                    302,
                )
                c.post(
                    reverse('lobby:ready', kwargs={'lobby_id': lobby.id}),
                    {'colore_armata': color},
                )
                c.post(reverse('lobby:ready', kwargs={'lobby_id': lobby.id}))

            lobby.refresh_from_db()
            self.assertTrue(lobby.can_start())
            self.assertEqual(
                p1_c.post(reverse('lobby:start', kwargs={'lobby_id': lobby.id})).status_code,
                302,
            )
            session = GameSession.objects.get(lobby=lobby)

            # Distinct secret missions assigned to all 4 players
            players = list(session.players.select_related('missione_segreta').order_by('ordine_turno'))
            mission_ids = [gp.missione_segreta_id for gp in players]
            self.assertTrue(all(mid is not None for mid in mission_ids))
            self.assertEqual(len(set(mission_ids)), 4)

            clients_by_user_id = {
                p1.id: (p1_c, AGGRESSIVE_PROFILE, True),
                p2.id: (p2_c, AGGRESSIVE_PROFILE, True),
                p3.id: (p3_c, AGGRESSIVE_PROFILE, True),
                p4.id: (p4_c, AGGRESSIVE_PROFILE, True),
            }
            stats = {'attacks': 0, 'conquests': 0, 'card_trades': 0}

            for _ in range(300):
                session.refresh_from_db()
                if session.stato == GameSession.Stato.TERMINATA:
                    break
                active = session.turno_corrente_player
                self.assertIsNotNone(active)
                c, prof, blitz = clients_by_user_id[active.user_id]
                self._drive_human_turn_via_http(c, session, prof, shared_rng, stats, blitz_lead=blitz)

            session.refresh_from_db()
            lobby.refresh_from_db()
            self.assertEqual(session.stato, GameSession.Stato.TERMINATA)
            self.assertIsNotNone(session.winner)
            self.assertEqual(lobby.stato, Lobby.Stato.CHIUSA)

            for u in (p1, p2, p3, p4):
                mr = MatchResult.objects.get(session=session, user=u)
                u.profile.refresh_from_db()
                self.assertEqual(u.profile.matches_played, 1)
                self.assertIsNotNone(u.profile.rank_tier)
                if session.winner.user_id == u.id:
                    self.assertEqual(mr.esito, MatchResult.Esito.VITTORIA)
                    self.assertEqual(mr.delta_lp, 34)  # 25 + 3*3 human opponents
                    self.assertEqual(u.profile.lp_points, 34)
                else:
                    self.assertEqual(mr.esito, MatchResult.Esito.SCONFITTA)
                    self.assertEqual(mr.delta_lp, -15)
                    self.assertEqual(u.profile.lp_points, 0)

            board_url = reverse('gamecore:match_board', kwargs={'session_id': session.id})
            victory_html = p1_c.get(board_url).content.decode('utf-8')
            self.assertIn('Partita Terminata', victory_html)

            won_mission = session.winner.missione_segreta
            print(
                f"[SIM2 MISSIONE_SEGRETA] winner={session.winner}, mission={won_mission.codice} "
                f"({won_mission.tipo_obiettivo}), turns={session.numero_turno}, "
                f"attacks={stats['attacks']}, conquests={stats['conquests']}, "
                f"card_trades={stats['card_trades']}, winner_lp={session.winner.user.profile.lp_points}"
            )
