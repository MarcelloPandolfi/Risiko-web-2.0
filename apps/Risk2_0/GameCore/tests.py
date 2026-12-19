from __future__ import annotations

import random
import uuid

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from Accounts.models import MatchResult, UserProfile
from GameCore.domain.ai_bot import AIBotHeuristic
from GameCore.domain.game_service import GameService
from GameCore.domain.rule_engine import (
    AIBotPlayer,
    Card,
    Continent,
    GameSession,
    HumanPlayer,
    MapBoard,
    MoveCommand,
    RuleEngine,
    SecretMission,
    Territory,
    TerritoryState,
)
from GameCore.domain.states import (
    AttackPhaseState,
    FinishedPhaseState,
    FortifyPhaseState,
    ReinforcePhaseState,
    SetupPhaseState,
)
from GameCore.domain.strategies import (
    AGGRESSIVE_PROFILE,
    BALANCED_PROFILE,
    DEFENSIVE_PROFILE,
    ConquistaTuttoStrategy,
    MissioneSegretaStrategy,
    get_ai_strategy_profile,
)
from GameCore.models import (
    Card as CardModel,
    Continent as ContinentModel,
    GamePlayer as GamePlayerModel,
    GameSession as GameSessionModel,
    PlayerCard as PlayerCardModel,
    SecretMission as SecretMissionModel,
    Territory as TerritoryModel,
    TerritoryAdjacency as TerritoryAdjacencyModel,
    TerritoryState as TerritoryStateModel,
)
from Lobby.models import Lobby, LobbyParticipant

User = get_user_model()


def _build_mini_board(p1, p2, troops_map: dict[str, tuple[object, int]] | None = None) -> MapBoard:
    """Build a small 4-territory, 2-continent graph: A-B-C-D (A,B in Cont1 +2; C,D in Cont2 +3)."""
    t_a = Territory("Alpha", "A", frozenset({"B"}))
    t_b = Territory("Beta", "B", frozenset({"A", "C"}))
    t_c = Territory("Gamma", "C", frozenset({"B", "D"}))
    t_d = Territory("Delta", "D", frozenset({"C"}))

    defaults = {
        "A": (p1, 5),
        "B": (p1, 3),
        "C": (p2, 2),
        "D": (p2, 2),
    }
    if troops_map:
        defaults.update(troops_map)

    terrs = {"A": t_a, "B": t_b, "C": t_c, "D": t_d}
    states = {
        code: TerritoryState(terrs[code], owner, count)
        for code, (owner, count) in defaults.items()
    }
    continents = {
        "Cont1": Continent("Cont1", 2, frozenset({"A", "B"})),
        "Cont2": Continent("Cont2", 3, frozenset({"C", "D"})),
    }
    return MapBoard(continents=continents, territory_states=states)


class RuleEngineDomainTests(SimpleTestCase):
    def setUp(self):
        self.engine = RuleEngine(rng=random.Random(42))
        self.p1 = HumanPlayer(1, "Alice", "ROSSO", available_troops=5, ordine_turno=1)
        self.p2 = HumanPlayer(2, "Bob", "BLU", available_troops=0, ordine_turno=2)
        self.board = _build_mini_board(self.p1, self.p2)
        self.session = GameSession(
            session_id=uuid.uuid4(),
            board=self.board,
            players=[self.p1, self.p2],
            mode_strategy=ConquistaTuttoStrategy(),
            current_phase=ReinforcePhaseState(),
            status="IN_CORSO",
            deck=[Card(10, "FANTE", "A"), Card(11, "CAVALIERE", "B")],
        )

    def test_initial_troops_table(self):
        self.assertEqual(self.engine.get_initial_troops(2), 40)
        self.assertEqual(self.engine.get_initial_troops(3), 35)
        self.assertEqual(self.engine.get_initial_troops(6), 20)
        with self.assertRaises(ValueError):
            self.engine.get_initial_troops(7)

    def test_reinforcements_include_continent_bonus(self):
        # p1 owns A & B -> base max(2//3, 3)=3 + Cont1 bonus 2 = 5
        self.assertEqual(self.engine.calculate_reinforcements(self.session, self.p1), 5)
        # p2 owns C & D -> base 3 + Cont2 bonus 3 = 6
        self.assertEqual(self.engine.calculate_reinforcements(self.session, self.p2), 6)

    def test_card_set_validation_and_bonuses(self):
        c_f1 = Card(1, "FANTE", "A")
        c_f2 = Card(2, "FANTE", "B")
        c_f3 = Card(3, "FANTE", "C")
        c_cav = Card(4, "CAVALIERE", "D")
        c_can = Card(5, "CANNONE", None)
        c_jol = Card(6, "JOLLY", None)

        self.assertTrue(self.engine.validate_card_set([c_f1, c_f2, c_f3]))
        self.assertEqual(self.engine.calculate_card_bonus([c_f1, c_f2, c_f3]), 6)

        self.assertTrue(self.engine.validate_card_set([c_f1, c_cav, c_can]))
        self.assertEqual(self.engine.calculate_card_bonus([c_f1, c_cav, c_can]), 10)

        self.assertTrue(self.engine.validate_card_set([c_f1, c_f2, c_jol]))
        self.assertEqual(self.engine.calculate_card_bonus([c_f1, c_f2, c_jol]), 12)

        # Duplicate card ID invalid
        self.assertFalse(self.engine.validate_card_set([c_f1, c_f1, c_f2]))
        # 2 same + 1 different (non-jolly) invalid
        self.assertFalse(self.engine.validate_card_set([c_f1, c_f2, c_cav]))

    def test_attack_conquest_and_elimination_transfers_cards(self):
        self.p1.available_troops = 0
        self.session.transition_to(AttackPhaseState())
        # Give p2 only territory C with 1 troop, and 2 cards
        self.board.get_territory_state("D").owner = self.p1
        self.board.get_territory_state("C").armate_presenti = 1
        self.board.get_territory_state("B").armate_presenti = 10
        self.p2.hand_cards = [Card(90, "FANTE", "A"), Card(91, "CANNONE", "B")]

        # Roll until conquered (deterministic seed converges fast)
        for _ in range(10):
            if self.session.status == "TERMINATA":
                break
            res = self.session.execute_action(
                self.p1.id,
                MoveCommand("attack", {"from_territory": "B", "to_territory": "C", "dice_count": 3}),
                self.engine,
            )
            self.assertTrue(res.success)

        self.assertEqual(self.session.status, "TERMINATA")
        self.assertEqual(self.session.winner, self.p1)
        self.assertTrue(self.p2.is_eliminated)
        self.assertEqual(self.p2.eliminated_by_player_id, self.p1.id)
        self.assertEqual(len(self.p1.hand_cards), 2)
        self.assertEqual(len(self.p2.hand_cards), 0)
        self.assertIsInstance(self.session.current_phase, FinishedPhaseState)


class StateMachineTests(SimpleTestCase):
    def setUp(self):
        self.engine = RuleEngine(rng=random.Random(7))
        self.p1 = HumanPlayer(1, "Alice", "ROSSO", available_troops=2, ordine_turno=1)
        self.p2 = HumanPlayer(2, "Bob", "BLU", available_troops=2, ordine_turno=2)
        self.board = _build_mini_board(self.p1, self.p2)

    def test_setup_transitions_to_reinforce_turn_1(self):
        session = GameSession(
            session_id=uuid.uuid4(),
            board=self.board,
            players=[self.p1, self.p2],
            mode_strategy=ConquistaTuttoStrategy(),
            current_phase=SetupPhaseState(),
            status="SETUP",
        )
        # p1 places 2 troops -> p2's turn in SETUP
        r1 = session.execute_action(
            1, MoveCommand("deploy_troops", {"territory_code": "A", "count": 2}), self.engine
        )
        self.assertTrue(r1.success)
        self.assertEqual(session.status, "SETUP")
        self.assertEqual(session.active_player.id, 2)

        # p2 places 2 troops -> SETUP finishes, transitions to IN_CORSO / RINFORZO for p1
        r2 = session.execute_action(
            2, MoveCommand("deploy_troops", {"territory_code": "C", "count": 2}), self.engine
        )
        self.assertTrue(r2.success)
        self.assertTrue(r2.phase_changed)
        self.assertEqual(session.status, "IN_CORSO")
        self.assertIsInstance(session.current_phase, ReinforcePhaseState)
        self.assertEqual(session.active_player.id, 1)
        self.assertEqual(self.p1.available_troops, 5)  # 3 base + 2 Cont1

    def test_full_turn_phase_cycle_and_card_draw(self):
        session = GameSession(
            session_id=uuid.uuid4(),
            board=self.board,
            players=[self.p1, self.p2],
            mode_strategy=ConquistaTuttoStrategy(),
            current_phase=ReinforcePhaseState(),
            status="IN_CORSO",
            deck=[Card(1, "FANTE", "A")],
        )
        # Cannot end_phase while troops remain
        fail_res = session.execute_action(1, MoveCommand("end_phase"), self.engine)
        self.assertFalse(fail_res.success)
        self.assertEqual(fail_res.error_code, "TROOPS_REMAINING")

        # Deploy remaining troops
        r_dep = session.execute_action(
            1, MoveCommand("deploy_troops", {"territory_code": "B", "count": 2}), self.engine
        )
        self.assertTrue(r_dep.success)

        # RINFORZO -> ATTACCO
        r_p1 = session.execute_action(1, MoveCommand("end_phase"), self.engine)
        self.assertTrue(r_p1.success)
        self.assertIsInstance(session.current_phase, AttackPhaseState)

        # Simulate a conquest this turn
        session.conquered_this_turn = True

        # ATTACCO -> SPOSTAMENTO
        r_p2 = session.execute_action(1, MoveCommand("end_phase"), self.engine)
        self.assertTrue(r_p2.success)
        self.assertIsInstance(session.current_phase, FortifyPhaseState)

        # Fortify A -> B ends turn, draws card for p1, advances to p2 with reinforcements
        r_fort = session.execute_action(
            1,
            MoveCommand("fortify", {"from_territory": "A", "to_territory": "B", "count": 2}),
            self.engine,
        )
        self.assertTrue(r_fort.success)
        self.assertIsNotNone(r_fort.drawn_card)
        self.assertEqual(len(self.p1.hand_cards), 1)
        self.assertEqual(session.active_player.id, 2)
        self.assertIsInstance(session.current_phase, ReinforcePhaseState)
        self.assertEqual(self.p2.available_troops, 8)  # 2 previous + 6 (3 base + 3 Cont2)

    def test_must_trade_cards_blocks_deploy_when_holding_5(self):
        self.p1.hand_cards = [
            Card(1, "FANTE", "A"),
            Card(2, "FANTE", "B"),
            Card(3, "FANTE", "C"),
            Card(4, "CAVALIERE", "D"),
            Card(5, "CANNONE", None),
        ]
        session = GameSession(
            session_id=uuid.uuid4(),
            board=self.board,
            players=[self.p1, self.p2],
            mode_strategy=ConquistaTuttoStrategy(),
            current_phase=ReinforcePhaseState(),
            status="IN_CORSO",
        )
        res = session.execute_action(
            1, MoveCommand("deploy_troops", {"territory_code": "A", "count": 1}), self.engine
        )
        self.assertFalse(res.success)
        self.assertEqual(res.error_code, "MUST_TRADE_CARDS")

        # Trade 3 cards -> succeeds and grants bonus troops
        trade = session.execute_action(
            1, MoveCommand("play_cards", {"card_ids": [1, 2, 3]}), self.engine
        )
        self.assertTrue(trade.success)
        self.assertEqual(len(self.p1.hand_cards), 2)
        self.assertEqual(self.p1.available_troops, 8)  # 2 + 6

    def test_setup_rejects_more_than_3_troops_per_turn(self):
        self.p1.available_troops = 5
        self.p2.available_troops = 5
        session = GameSession(
            session_id=uuid.uuid4(),
            board=self.board,
            players=[self.p1, self.p2],
            mode_strategy=ConquistaTuttoStrategy(),
            current_phase=SetupPhaseState(),
            status="SETUP",
        )
        bad = session.execute_action(
            1, MoveCommand("deploy_troops", {"territory_code": "A", "count": 4}), self.engine
        )
        self.assertFalse(bad.success)
        self.assertEqual(bad.error_code, "SETUP_MAX_DEPLOY_EXCEEDED")

        ok = session.execute_action(
            1, MoveCommand("deploy_troops", {"territory_code": "A", "count": 3}), self.engine
        )
        self.assertTrue(ok.success)
        self.assertEqual(self.p1.available_troops, 2)
        self.assertEqual(session.active_player.id, 2)

    def test_attack_post_conquest_move_troops_clamping(self):
        class DeterministicCasualtyEngine(RuleEngine):
            def roll_dice(self, dice_count_attacker: int, dice_count_defender: int):
                # Attacker loses 1, defender loses 2 (conquered)
                return [6, 5, 1], [6, 2], 1, 2

        engine = DeterministicCasualtyEngine()
        self.board.get_territory_state("B").armate_presenti = 6
        self.board.get_territory_state("C").armate_presenti = 2
        session = GameSession(
            session_id=uuid.uuid4(),
            board=self.board,
            players=[self.p1, self.p2],
            mode_strategy=ConquistaTuttoStrategy(),
            current_phase=AttackPhaseState(),
            status="IN_CORSO",
        )
        # Request moving 5 troops (all 6-1 before casualties), but 1 attacker died so max legal is 4
        res = session.execute_action(
            1,
            MoveCommand(
                "attack",
                {"from_territory": "B", "to_territory": "C", "dice_count": 3, "move_troops": 5},
            ),
            engine,
        )
        self.assertTrue(res.success)
        self.assertTrue(res.combat_outcome.conquered)
        self.assertEqual(self.board.get_territory_state("B").armate_presenti, 1)
        self.assertEqual(self.board.get_territory_state("C").armate_presenti, 4)
        self.assertEqual(res.payload["from_troops"], 1)
        self.assertEqual(res.payload["to_troops"], 4)

    def test_fortify_completing_secret_mission_ends_game_immediately(self):
        self.p1.secret_mission = SecretMission(
            "M_18_TERR_2",
            "Conquista 2 territori con almeno 2 armate ciascuno",
            "CONQUISTA_TERRITORI",
            {"min_territories": 2, "min_troops_per_territory": 2},
        )
        self.board.get_territory_state("A").armate_presenti = 5
        self.board.get_territory_state("B").armate_presenti = 1
        session = GameSession(
            session_id=uuid.uuid4(),
            board=self.board,
            players=[self.p1, self.p2],
            mode_strategy=MissioneSegretaStrategy(),
            current_phase=FortifyPhaseState(),
            status="IN_CORSO",
            turn_number=1,
        )
        res = session.execute_action(
            1,
            MoveCommand("fortify", {"from_territory": "A", "to_territory": "B", "count": 1}),
            self.engine,
        )
        self.assertTrue(res.success)
        self.assertEqual(session.status, "TERMINATA")
        self.assertEqual(session.winner, self.p1)
        self.assertEqual(res.winner, self.p1)
        self.assertIsInstance(session.current_phase, FinishedPhaseState)
        # Active player and turn number must NOT have advanced to p2
        self.assertEqual(session.active_player.id, self.p1.id)
        self.assertEqual(session.turn_number, 1)


class StrategyTests(SimpleTestCase):
    def test_ai_strategy_profiles(self):
        self.assertEqual(get_ai_strategy_profile("FACILE"), DEFENSIVE_PROFILE)
        self.assertEqual(get_ai_strategy_profile("defensive"), DEFENSIVE_PROFILE)
        self.assertEqual(get_ai_strategy_profile("MEDIO"), BALANCED_PROFILE)
        self.assertEqual(get_ai_strategy_profile("balanced"), BALANCED_PROFILE)
        self.assertEqual(get_ai_strategy_profile("DIFFICILE"), AGGRESSIVE_PROFILE)
        self.assertEqual(get_ai_strategy_profile("aggressive"), AGGRESSIVE_PROFILE)

    def test_secret_mission_continents_and_territories_and_destroy(self):
        p1 = HumanPlayer(1, "Alice", "ROSSO", 0, 1)
        p2 = HumanPlayer(2, "Bob", "BLU", 0, 2)
        p3 = HumanPlayer(3, "Carol", "VERDE", 0, 3)
        board = _build_mini_board(p1, p2)
        board.get_territory_state("D").owner = p3
        session = GameSession(
            session_id=uuid.uuid4(),
            board=board,
            players=[p1, p2, p3],
            mode_strategy=MissioneSegretaStrategy(),
            current_phase=AttackPhaseState(),
            status="IN_CORSO",
        )
        strat = MissioneSegretaStrategy()

        # 1. CONQUISTA_CONTINENTI
        p1.secret_mission = SecretMission("M1", "Cont1", "CONQUISTA_CONTINENTI", {"continents": ["Cont1"]})
        self.assertTrue(strat.is_victory_met(session, p1))
        p1.secret_mission = SecretMission("M2", "Cont1+1", "CONQUISTA_CONTINENTI", {"continents": ["Cont1"], "extra_continents": 1})
        self.assertFalse(strat.is_victory_met(session, p1))

        # 2. CONQUISTA_TERRITORI with min_troops_per_territory=2
        p1.secret_mission = SecretMission(
            "M3", "2 terr with 2 troops", "CONQUISTA_TERRITORI",
            {"min_territories": 2, "min_troops_per_territory": 2},
        )
        self.assertTrue(strat.is_victory_met(session, p1))

        # 3. DISTRUGGI_ARMATA
        p1.secret_mission = SecretMission(
            "M4", "Destroy BLU", "DISTRUGGI_ARMATA",
            {"target_color": "BLU", "fallback_territories": 3},
        )
        self.assertFalse(strat.is_victory_met(session, p1))
        p2.is_eliminated = True
        p2.eliminated_by_player_id = p1.id
        self.assertTrue(strat.is_victory_met(session, p1))

        # Eliminated by someone else -> falls back to fallback_territories (3)
        p2.eliminated_by_player_id = p3.id
        self.assertFalse(strat.is_victory_met(session, p1))


class AIBotDomainTests(SimpleTestCase):
    def test_ai_bot_plays_full_turn_with_mandatory_card_trade(self):
        rng = random.Random(123)
        engine = RuleEngine(rng=rng)
        bot1 = AIBotPlayer(
            1, "BotRosso", "ROSSO", available_troops=5, ordine_turno=1,
            bot_difficulty="DIFFICILE",
            heuristic=AIBotHeuristic("DIFFICILE", engine=engine, rng=rng),
            hand_cards=[
                Card(1, "FANTE", "A"),
                Card(2, "CAVALIERE", "B"),
                Card(3, "CANNONE", "C"),
                Card(4, "FANTE", "D"),
                Card(5, "JOLLY", None),
            ],
        )
        bot2 = AIBotPlayer(
            2, "BotBlu", "BLU", available_troops=0, ordine_turno=2,
            bot_difficulty="FACILE",
            heuristic=AIBotHeuristic("FACILE", engine=engine, rng=rng),
        )
        board = _build_mini_board(bot1, bot2)
        session = GameSession(
            session_id=uuid.uuid4(),
            board=board,
            players=[bot1, bot2],
            mode_strategy=ConquistaTuttoStrategy(),
            current_phase=ReinforcePhaseState(),
            status="IN_CORSO",
            deck=[Card(20, "FANTE", "A"), Card(21, "CANNONE", "B")],
        )

        results = bot1.heuristic.play_full_turn(session, engine, bot1)
        self.assertTrue(len(results) > 0)
        # Either bot1 won or passed turn cleanly to bot2
        if session.status == "IN_CORSO":
            self.assertEqual(session.active_player.id, bot2.id)
            self.assertEqual(bot1.available_troops, 0)
            self.assertLess(len(bot1.hand_cards), 5)

    def test_bot_vs_bot_multi_turn_stability(self):
        rng = random.Random(99)
        engine = RuleEngine(rng=rng)
        b1 = AIBotPlayer(1, "B1", "ROSSO", 5, 1, "DIFFICILE", AIBotHeuristic("DIFFICILE", engine=engine, rng=rng))
        b2 = AIBotPlayer(2, "B2", "BLU", 0, 2, "MEDIO", AIBotHeuristic("MEDIO", engine=engine, rng=rng))
        board = _build_mini_board(b1, b2)
        session = GameSession(
            session_id=uuid.uuid4(),
            board=board,
            players=[b1, b2],
            mode_strategy=ConquistaTuttoStrategy(),
            current_phase=ReinforcePhaseState(),
            status="IN_CORSO",
            deck=[Card(i, "FANTE", "A") for i in range(1, 20)],
        )

        for _ in range(12):
            if session.status == "TERMINATA":
                break
            active = session.active_player
            res_list = active.heuristic.play_full_turn(session, engine, active)
            self.assertTrue(len(res_list) > 0)

        self.assertIn(session.status, ("IN_CORSO", "TERMINATA"))

    def test_ai_choose_attack_passes_move_troops_for_large_stack(self):
        rng = random.Random(10)
        engine = RuleEngine(rng=rng)
        b1 = AIBotPlayer(1, "B1", "ROSSO", 0, 1, "DIFFICILE", AIBotHeuristic("DIFFICILE", engine=engine, rng=rng))
        b2 = AIBotPlayer(2, "B2", "BLU", 0, 2, "MEDIO", AIBotHeuristic("MEDIO", engine=engine, rng=rng))
        board = _build_mini_board(b1, b2, {"A": (b1, 1), "B": (b1, 10), "C": (b2, 1), "D": (b2, 1)})
        session = GameSession(
            session_id=uuid.uuid4(),
            board=board,
            players=[b1, b2],
            mode_strategy=ConquistaTuttoStrategy(),
            current_phase=AttackPhaseState(),
            status="IN_CORSO",
        )
        cmd = b1.heuristic.choose_attack(session, b1)
        self.assertEqual(cmd.action_type, "attack")
        self.assertEqual(cmd.payload["from_territory"], "B")
        self.assertEqual(cmd.payload["to_territory"], "C")
        self.assertGreater(cmd.payload["move_troops"], 3)
        self.assertEqual(cmd.payload["move_troops"], 9)


class GameServiceIntegrationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="commander", password="password123")
        self.service = GameService(rng=random.Random(2026))

    def test_world_map_fixture_loads_all_entities(self):
        self.service.ensure_world_map_loaded()
        self.assertEqual(ContinentModel.objects.count(), 6)
        self.assertEqual(TerritoryModel.objects.count(), 42)
        self.assertEqual(TerritoryAdjacencyModel.objects.count(), 166)
        self.assertEqual(CardModel.objects.count(), 44)
        self.assertEqual(SecretMissionModel.objects.count(), 12)

    def test_create_match_auto_deploy_and_get_session_state(self):
        session = self.service.create_match(
            self.user, num_bots=2, bot_difficulty="MEDIO", modalita="MISSIONE_SEGRETA"
        )
        self.assertEqual(session.stato, GameSessionModel.Stato.IN_CORSO)
        self.assertEqual(session.fase_turno, GameSessionModel.FaseTurno.RINFORZO)
        self.assertEqual(session.players.count(), 3)
        self.assertEqual(session.territory_states.count(), 42)

        # Every player received a unique secret mission
        missions = list(session.players.values_list("missione_segreta_id", flat=True))
        self.assertTrue(all(m is not None for m in missions))
        self.assertEqual(len(set(missions)), 3)

        state = self.service.get_session_state(session.id)
        self.assertEqual(len(state["territories"]), 42)
        self.assertEqual(state["active_player"].user, self.user)
        self.assertGreaterEqual(state["active_player"].armate_riserva, 3)
        self.assertEqual(len(state["action_log"]), 1)

    def test_start_match_manual_setup_flow(self):
        lobby = Lobby.objects.create(
            nome_stanza="Setup Room",
            codice_entrata="SETUP123",
            host=self.user,
            max_giocatori=2,
            num_bot=1,
        )
        LobbyParticipant.objects.create(lobby=lobby, user=self.user, is_bot=False)
        session = self.service.start_match(lobby, auto_deploy_initial=False)

        self.assertEqual(session.stato, GameSessionModel.Stato.SETUP)
        human = session.players.get(user=self.user)
        owned_ts = session.territory_states.filter(owner_player=human).first()

        # Setup rejects deploying > 3 troops in a single turn
        bad = self.service.place_troops(session.id, human.id, owned_ts.territory.codice_svg, 4)
        self.assertFalse(bad.success)
        self.assertEqual(bad.error_code, "SETUP_MAX_DEPLOY_EXCEEDED")

        # Alternate human (<=3) and bot setup placements until IN_CORSO
        for _ in range(30):
            session.refresh_from_db()
            if session.stato == GameSessionModel.Stato.IN_CORSO:
                break
            human.refresh_from_db()
            if session.turno_corrente_player_id == human.id and human.armate_riserva > 0:
                qty = min(3, human.armate_riserva)
                res = self.service.place_troops(session.id, human.id, owned_ts.territory.codice_svg, qty)
                self.assertTrue(res.success)
            self.service.run_pending_ai_turns(session.id, max_turns=2)

        session.refresh_from_db()
        self.assertEqual(session.stato, GameSessionModel.Stato.IN_CORSO)
        self.assertEqual(session.turno_corrente_player_id, human.id)

    def test_full_human_and_ai_turn_cycle(self):
        session = self.service.create_match(self.user, num_bots=2, bot_difficulty="MEDIO")
        human = session.players.get(user=self.user)

        # 1. Human places all reinforcements
        owned_ts = session.territory_states.filter(owner_player=human).first()
        r_place = self.service.place_troops(
            session.id, human.id, owned_ts.territory.codice_svg, human.armate_riserva
        )
        self.assertTrue(r_place.success)

        # 2. End RINFORZO -> ATTACCO
        r_att_phase = self.service.end_phase(session.id, human.id)
        self.assertTrue(r_att_phase.success)
        session.refresh_from_db()
        self.assertEqual(session.fase_turno, GameSessionModel.FaseTurno.ATTACCO)

        # 3. Execute a legal attack if one exists
        state = self.service.get_session_state(session.id)
        if state["legal_attacks"]:
            atk = state["legal_attacks"][0]
            r_atk = self.service.attack(
                session.id, human.id, atk["from_code"], atk["to_code"], atk["max_dice"]
            )
            self.assertTrue(r_atk.success)
            self.assertIsNotNone(r_atk.combat_outcome)

        # 4. End human turn (ATTACCO -> SPOSTAMENTO -> next player)
        r_end = self.service.end_turn(session.id, human.id)
        self.assertTrue(r_end.success)
        session.refresh_from_db()
        self.assertTrue(session.turno_corrente_player.is_bot)

        # 5. Run all pending AI turns -> should return to human on Turn 2 (or match finished)
        ai_results = self.service.run_pending_ai_turns(session.id, max_turns=5)
        self.assertGreater(len(ai_results), 0)

        session.refresh_from_db()
        if session.stato == GameSessionModel.Stato.IN_CORSO:
            self.assertEqual(session.turno_corrente_player_id, human.id)
            self.assertEqual(session.numero_turno, 2)
            self.assertGreaterEqual(session.turno_corrente_player.armate_riserva, 3)

        # Action log recorded events
        self.assertGreater(len(session.action_log), 2)

    def test_trade_cards_persistence(self):
        session = self.service.create_match(self.user, num_bots=1)
        human = session.players.get(user=self.user)
        cards = list(CardModel.objects.filter(tipo_simbolo=CardModel.TipoSimbolo.FANTE)[:3])
        for c in cards:
            PlayerCardModel.objects.create(game_player=human, card=c, is_used=False)

        reserve_before = human.armate_riserva
        res = self.service.trade_cards(session.id, human.id, [c.id for c in cards])
        self.assertTrue(res.success)

        human.refresh_from_db()
        self.assertEqual(human.armate_riserva, reserve_before + 6)
        self.assertEqual(PlayerCardModel.objects.filter(game_player=human, is_used=False).count(), 0)
        self.assertEqual(PlayerCardModel.objects.filter(game_player__session=session, is_used=True).count(), 3)

    def test_victory_detection_persists_terminata_and_closes_lobby(self):
        session = self.service.create_match(self.user, num_bots=1)
        human = session.players.get(user=self.user)
        bot = session.players.get(is_bot=True)

        # Give human 41 territories and leave bot with 1 territory (1 troop) adjacent to a strong human territory
        all_ts = list(session.territory_states.select_related("territory").all())
        target_ts = all_ts[0]
        adj_ids = set(
            TerritoryAdjacencyModel.objects.filter(territory_a=target_ts.territory)
            .values_list("territory_b_id", flat=True)
        )
        attacker_ts = next(ts for ts in all_ts if ts.territory_id in adj_ids)

        for ts in all_ts:
            if ts.id == target_ts.id:
                ts.owner_player = bot
                ts.armate_presenti = 1
            elif ts.id == attacker_ts.id:
                ts.owner_player = human
                ts.armate_presenti = 30
            else:
                ts.owner_player = human
                ts.armate_presenti = 2
        TerritoryStateModel.objects.bulk_update(all_ts, ["owner_player", "armate_presenti"])

        human.armate_riserva = 0
        human.save(update_fields=["armate_riserva"])
        session.fase_turno = GameSessionModel.FaseTurno.ATTACCO
        session.save(update_fields=["fase_turno"])

        for _ in range(15):
            session.refresh_from_db()
            if session.stato == GameSessionModel.Stato.TERMINATA:
                break
            res = self.service.attack(
                session.id,
                human.id,
                attacker_ts.territory.codice_svg,
                target_ts.territory.codice_svg,
                3,
            )
            self.assertTrue(res.success)

        session.refresh_from_db()
        self.assertEqual(session.stato, GameSessionModel.Stato.TERMINATA)
        self.assertEqual(session.winner_id, human.id)
        self.assertIsNotNone(session.ended_at)
        session.lobby.refresh_from_db()
        self.assertEqual(session.lobby.stato, Lobby.Stato.CHIUSA)

        # Verify MatchResult & UserProfile LP/stats/rank_tier were recorded
        mr = MatchResult.objects.get(session=session, user=self.user)
        self.assertEqual(mr.esito, MatchResult.Esito.VITTORIA)
        self.assertGreater(mr.delta_lp, 0)
        self.assertEqual(mr.territori_finali, 42)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.wins, 1)
        self.assertEqual(profile.matches_played, 1)
        self.assertEqual(profile.lp_points, mr.delta_lp)
        self.assertIsNotNone(profile.rank_tier)
