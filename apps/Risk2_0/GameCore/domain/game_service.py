from __future__ import annotations

import random
import uuid
from typing import Any
from uuid import UUID

from django.core.management import call_command
from django.db import transaction
from django.utils import timezone

from GameCore.domain.ai_bot import AIBotHeuristic
from GameCore.domain.rule_engine import (
    AIBotPlayer,
    Card as DomainCard,
    Continent as DomainContinent,
    GamePlayer as DomainGamePlayer,
    GameSession as DomainGameSession,
    HumanPlayer,
    MapBoard,
    MoveCommand,
    MoveResult,
    RuleEngine,
    SecretMission as DomainSecretMission,
    Territory as DomainTerritory,
    TerritoryState as DomainTerritoryState,
)
from GameCore.domain.states import phase_state_from_name
from GameCore.domain.strategies import get_game_mode_strategy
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

AVAILABLE_COLORS = [
    GamePlayerModel.ColoreArmata.ROSSO,
    GamePlayerModel.ColoreArmata.BLU,
    GamePlayerModel.ColoreArmata.VERDE,
    GamePlayerModel.ColoreArmata.GIALLO,
    GamePlayerModel.ColoreArmata.NERO,
    GamePlayerModel.ColoreArmata.VIOLA,
]

MAX_ACTION_LOG_ENTRIES = 100


class GameService:
    """Application service orchestrating Risk Web 2.0 matches with Django ORM persistence."""

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.engine = RuleEngine(rng=self.rng)

    # ------------------------------------------------------------------
    # Fixture & match creation
    # ------------------------------------------------------------------

    @staticmethod
    def ensure_world_map_loaded() -> None:
        """Load world_map.json fixture if the 42 territories are not yet in DB."""
        if TerritoryModel.objects.count() < 42:
            call_command("loaddata", "world_map.json", verbosity=0)

    @transaction.atomic
    def start_match(
        self,
        lobby: Lobby,
        auto_deploy_initial: bool = True,
    ) -> GameSessionModel:
        """Create and initialize a GameSession from a Lobby."""
        existing = GameSessionModel.objects.filter(lobby=lobby).first()
        if existing is not None:
            return existing

        self.ensure_world_map_loaded()

        participants = list(
            lobby.participants.select_related("user").order_by("joined_at")
        )

        # Ensure at least the host is included if participants list is empty
        if not participants:
            host_part = LobbyParticipant.objects.create(
                lobby=lobby,
                user=lobby.host,
                is_bot=False,
                is_ready=True,
            )
            participants.append(host_part)

        # Auto-fill bots if lobby.num_bot exceeds current bot participants
        current_bots = sum(1 for p in participants if p.is_bot)
        bots_to_add = max(0, lobby.num_bot - current_bots)
        for _ in range(bots_to_add):
            bot_part = LobbyParticipant.objects.create(
                lobby=lobby,
                user=None,
                is_bot=True,
                bot_difficulty=LobbyParticipant.BotDifficulty.MEDIO,
                is_ready=True,
            )
            participants.append(bot_part)

        num_players = len(participants)
        if num_players < 2 or num_players > 6:
            raise ValueError(
                f"Una partita richiede tra 2 e 6 giocatori (trovati: {num_players})."
            )

        # Humans first (preserving join order), then bots so human gets Turn 1
        humans = [p for p in participants if not p.is_bot]
        bots = [p for p in participants if p.is_bot]
        ordered_participants = humans + bots

        # Assign unique colors
        used_colors = {
            p.colore_armata for p in ordered_participants if p.colore_armata
        }
        remaining_colors = [c for c in AVAILABLE_COLORS if c not in used_colors]

        # Secret missions if needed
        missions_pool: list[SecretMissionModel] = []
        if lobby.modalita == Lobby.Modalita.MISSIONE_SEGRETA:
            missions_pool = list(SecretMissionModel.objects.all())
            self.rng.shuffle(missions_pool)

        orm_session = GameSessionModel.objects.create(
            id=lobby.session_id_univoco,
            lobby=lobby,
            modalita=lobby.modalita,
            stato=(
                GameSessionModel.Stato.IN_CORSO
                if auto_deploy_initial
                else GameSessionModel.Stato.SETUP
            ),
            fase_turno=GameSessionModel.FaseTurno.RINFORZO,
            numero_turno=1,
            conquered_this_turn=False,
            action_log=[],
        )

        orm_players: list[GamePlayerModel] = []
        for idx, participant in enumerate(ordered_participants, start=1):
            color = participant.colore_armata or remaining_colors.pop(0)
            mission = missions_pool.pop() if missions_pool else None
            bot_diff = (
                participant.bot_difficulty or GamePlayerModel.BotDifficulty.MEDIO
                if participant.is_bot
                else None
            )
            gp = GamePlayerModel.objects.create(
                session=orm_session,
                user=participant.user if not participant.is_bot else None,
                is_bot=participant.is_bot,
                bot_difficulty=bot_diff,
                colore_armata=color,
                armate_riserva=0,
                missione_segreta=mission,
                is_eliminated=False,
                ordine_turno=idx,
            )
            orm_players.append(gp)

        # Distribute all 42 territories round-robin
        territories = list(TerritoryModel.objects.all())
        self.rng.shuffle(territories)

        player_ts: dict[int, list[TerritoryStateModel]] = {
            gp.id: [] for gp in orm_players
        }
        ts_to_create: list[TerritoryStateModel] = []
        for idx, territory in enumerate(territories):
            owner = orm_players[idx % num_players]
            ts_to_create.append(
                TerritoryStateModel(
                    session=orm_session,
                    territory=territory,
                    owner_player=owner,
                    armate_presenti=1,
                )
            )
        TerritoryStateModel.objects.bulk_create(ts_to_create)

        created_states = list(
            TerritoryStateModel.objects.filter(session=orm_session).select_related(
                "territory", "owner_player"
            )
        )
        for ts in created_states:
            player_ts[ts.owner_player_id].append(ts)

        initial_troops = self.engine.get_initial_troops(num_players)

        if auto_deploy_initial:
            # Distribute remaining initial troops across each player's territories
            states_to_update: list[TerritoryStateModel] = []
            for gp in orm_players:
                owned = player_ts[gp.id]
                remaining = max(0, initial_troops - len(owned))
                for _ in range(remaining):
                    chosen = self.rng.choice(owned)
                    chosen.armate_presenti += 1
                states_to_update.extend(owned)
            TerritoryStateModel.objects.bulk_update(
                states_to_update, ["armate_presenti"]
            )

            # Turn 1 reinforcements for first player
            first_player = orm_players[0]
            orm_session.turno_corrente_player = first_player
            orm_session.save(update_fields=["turno_corrente_player"])

            domain_session, _, _ = self._load_domain_session(orm_session)
            t1_reinforcements = self.engine.calculate_reinforcements(
                domain_session, domain_session.active_player
            )
            first_player.armate_riserva = t1_reinforcements
            first_player.save(update_fields=["armate_riserva"])
        else:
            for gp in orm_players:
                owned_count = len(player_ts[gp.id])
                gp.armate_riserva = max(0, initial_troops - owned_count)
                gp.save(update_fields=["armate_riserva"])
            orm_session.turno_corrente_player = orm_players[0]

        orm_session.action_log = [
            {
                "turn": 1,
                "phase": "RINFORZO" if auto_deploy_initial else "SETUP",
                "player": self._player_label(orm_players[0]),
                "color": orm_players[0].colore_armata,
                "event_type": "match_started",
                "message": (
                    f"Partita avviata ({orm_session.get_modalita_display()}) con "
                    f"{num_players} giocatori. Turno di {self._player_label(orm_players[0])}."
                ),
                "details": {"num_players": num_players, "modalita": orm_session.modalita},
            }
        ]
        orm_session.save(update_fields=["turno_corrente_player", "action_log"])

        lobby.stato = Lobby.Stato.IN_CORSO
        lobby.save(update_fields=["stato"])

        return orm_session

    @transaction.atomic
    def create_match(
        self,
        host_user,
        num_bots: int = 2,
        bot_difficulty: str = "MEDIO",
        modalita: str = "CONQUISTA_TUTTO",
        auto_deploy_initial: bool = True,
        room_name: str = "Partita Rapida vs AI",
    ) -> GameSessionModel:
        """Convenience helper creating a Lobby + bots and immediately starting a match."""
        num_bots = max(1, min(5, int(num_bots)))
        code = uuid.uuid4().hex[:8].upper()
        lobby = Lobby.objects.create(
            nome_stanza=room_name,
            codice_entrata=code,
            host=host_user,
            max_giocatori=1 + num_bots,
            num_bot=num_bots,
            modalita=modalita,
            stato=Lobby.Stato.PIENA,
        )
        LobbyParticipant.objects.create(
            lobby=lobby,
            user=host_user,
            is_bot=False,
            colore_armata=AVAILABLE_COLORS[0],
            is_ready=True,
        )
        for idx in range(num_bots):
            LobbyParticipant.objects.create(
                lobby=lobby,
                user=None,
                is_bot=True,
                bot_difficulty=bot_difficulty,
                colore_armata=AVAILABLE_COLORS[idx + 1],
                is_ready=True,
            )
        return self.start_match(lobby, auto_deploy_initial=auto_deploy_initial)

    # ------------------------------------------------------------------
    # Read-only state snapshot for views/templates
    # ------------------------------------------------------------------

    def get_session_state(self, session_id: UUID | str) -> dict[str, Any]:
        """Return a template-friendly snapshot of the match state and legal moves."""
        orm_session = (
            GameSessionModel.objects.select_related(
                "lobby", "turno_corrente_player", "turno_corrente_player__user", "winner", "winner__user"
            )
            .get(pk=session_id)
        )
        players = list(
            orm_session.players.select_related("user", "missione_segreta")
            .prefetch_related("cards_in_hand__card__territory")
            .order_by("ordine_turno")
        )
        territory_states = list(
            orm_session.territory_states.select_related(
                "territory", "territory__continent", "owner_player", "owner_player__user"
            ).order_by("territory__continent__nome", "territory__nome")
        )
        territories_by_code = {
            ts.territory.codice_svg: ts for ts in territory_states
        }
        continents = list(ContinentModel.objects.all().order_by("nome"))

        domain_session, _, _ = self._load_domain_session(orm_session)
        active_domain_player = domain_session.active_player

        valid_card_sets = [
            [c.id for c in card_set]
            for card_set in self.engine.get_valid_card_sets(active_domain_player)
        ]

        legal_attacks = []
        if orm_session.stato == GameSessionModel.Stato.IN_CORSO and orm_session.fase_turno == GameSessionModel.FaseTurno.ATTACCO:
            for src, dst, max_dice in self.engine.get_legal_attacks(domain_session, active_domain_player):
                legal_attacks.append(
                    {
                        "from_code": src.territory.code,
                        "from_name": src.territory.name,
                        "to_code": dst.territory.code,
                        "to_name": dst.territory.name,
                        "max_dice": max_dice,
                        "from_troops": src.armate_presenti,
                        "to_troops": dst.armate_presenti,
                    }
                )

        legal_fortifies = []
        if orm_session.stato == GameSessionModel.Stato.IN_CORSO and orm_session.fase_turno == GameSessionModel.FaseTurno.SPOSTAMENTO:
            for src, dst, max_movable in self.engine.get_legal_fortifies(domain_session, active_domain_player):
                legal_fortifies.append(
                    {
                        "from_code": src.territory.code,
                        "from_name": src.territory.name,
                        "to_code": dst.territory.code,
                        "to_name": dst.territory.name,
                        "max_movable": max_movable,
                    }
                )

        # Territory count per player
        territory_counts: dict[int, int] = {p.id: 0 for p in players}
        troop_counts: dict[int, int] = {p.id: 0 for p in players}
        for ts in territory_states:
            territory_counts[ts.owner_player_id] = territory_counts.get(ts.owner_player_id, 0) + 1
            troop_counts[ts.owner_player_id] = troop_counts.get(ts.owner_player_id, 0) + ts.armate_presenti

        return {
            "session": orm_session,
            "players": players,
            "active_player": orm_session.turno_corrente_player,
            "territories": territories_by_code,
            "territories_list": territory_states,
            "continents": continents,
            "territory_counts": territory_counts,
            "troop_counts": troop_counts,
            "valid_card_sets": valid_card_sets,
            "must_trade_cards": self.engine.must_trade_cards(active_domain_player) and bool(valid_card_sets),
            "legal_attacks": legal_attacks,
            "legal_fortifies": legal_fortifies,
            "action_log": list(reversed(orm_session.action_log or [])),
        }

    # ------------------------------------------------------------------
    # Player action endpoints
    # ------------------------------------------------------------------

    @transaction.atomic
    def place_troops(
        self,
        session_id: UUID | str,
        player_id: int,
        territory_code: str,
        count: int = 1,
    ) -> MoveResult:
        return self._execute_single_command(
            session_id,
            player_id,
            MoveCommand(
                "deploy_troops",
                {"territory_code": territory_code, "count": int(count)},
            ),
        )

    @transaction.atomic
    def trade_cards(
        self,
        session_id: UUID | str,
        player_id: int,
        card_ids: list[int],
    ) -> MoveResult:
        return self._execute_single_command(
            session_id,
            player_id,
            MoveCommand("play_cards", {"card_ids": [int(c) for c in card_ids]}),
        )

    @transaction.atomic
    def attack(
        self,
        session_id: UUID | str,
        player_id: int,
        from_code: str,
        to_code: str,
        dice_count: int | None = None,
        move_troops: int | None = None,
    ) -> MoveResult:
        payload: dict[str, Any] = {
            "from_territory": from_code,
            "to_territory": to_code,
        }
        if dice_count is not None:
            payload["dice_count"] = int(dice_count)
        if move_troops is not None:
            payload["move_troops"] = int(move_troops)
        return self._execute_single_command(
            session_id,
            player_id,
            MoveCommand("attack", payload),
        )

    @transaction.atomic
    def fortify(
        self,
        session_id: UUID | str,
        player_id: int,
        from_code: str,
        to_code: str,
        count: int,
    ) -> MoveResult:
        return self._execute_single_command(
            session_id,
            player_id,
            MoveCommand(
                "fortify",
                {
                    "from_territory": from_code,
                    "to_territory": to_code,
                    "count": int(count),
                },
            ),
        )

    @transaction.atomic
    def end_phase(self, session_id: UUID | str, player_id: int) -> MoveResult:
        return self._execute_single_command(
            session_id,
            player_id,
            MoveCommand("end_phase"),
        )

    @transaction.atomic
    def end_turn(self, session_id: UUID | str, player_id: int) -> MoveResult:
        """Advance through remaining phases of the active player's turn."""
        orm_session = self._get_locked_session(session_id)
        domain_session, orm_players, orm_ts_map = self._load_domain_session(orm_session)

        if domain_session.status != "IN_CORSO":
            return MoveResult.fail("SESSION_NOT_ACTIVE", "La partita non è in corso")
        if domain_session.active_player.id != player_id:
            return MoveResult.fail("NOT_YOUR_TURN", "Non è il tuo turno")

        last_result = MoveResult.fail("CANNOT_END_TURN", "Impossibile terminare il turno")
        new_logs: list[dict[str, Any]] = []

        for _ in range(3):
            if domain_session.status != "IN_CORSO" or domain_session.active_player.id != player_id:
                break
            acting = domain_session.active_player
            phase_before = domain_session.current_phase.get_phase_name()
            res = domain_session.execute_action(
                player_id, MoveCommand("end_phase"), self.engine
            )
            last_result = res
            if not res.success:
                break
            new_logs.append(self._format_log(domain_session, acting, phase_before, res))

        if last_result.success:
            self._persist_domain_session(
                orm_session, domain_session, orm_players, orm_ts_map, new_logs
            )
        return last_result

    # ------------------------------------------------------------------
    # AI Bot turn execution
    # ------------------------------------------------------------------

    @transaction.atomic
    def run_ai_turn(self, session_id: UUID | str) -> list[MoveResult]:
        """Run a full turn (or SETUP step) for the active AI bot player."""
        orm_session = self._get_locked_session(session_id)
        domain_session, orm_players, orm_ts_map = self._load_domain_session(orm_session)

        if domain_session.status not in ("SETUP", "IN_CORSO"):
            return []

        active = domain_session.active_player
        if not active.is_bot or not isinstance(active, AIBotPlayer):
            return []

        heuristic = active.heuristic or AIBotHeuristic(
            difficulty=active.bot_difficulty, engine=self.engine, rng=self.rng
        )
        active.heuristic = heuristic

        turn_before = domain_session.turn_number
        results = heuristic.play_full_turn(domain_session, self.engine, active)

        new_logs: list[dict[str, Any]] = []
        for res in results:
            if res.success:
                new_logs.append(
                    self._format_log(
                        domain_session,
                        active,
                        res.payload.get("from_phase", domain_session.current_phase.get_phase_name()),
                        res,
                        turn_override=turn_before,
                    )
                )

        self._persist_domain_session(
            orm_session, domain_session, orm_players, orm_ts_map, new_logs
        )
        return results

    @transaction.atomic
    def run_pending_ai_turns(
        self,
        session_id: UUID | str,
        max_turns: int = 10,
    ) -> list[MoveResult]:
        """Run consecutive AI turns until a human is active, match ends, or max_turns is hit."""
        all_results: list[MoveResult] = []
        for _ in range(max_turns):
            orm_session = self._get_locked_session(session_id)
            if orm_session.stato not in (
                GameSessionModel.Stato.SETUP,
                GameSessionModel.Stato.IN_CORSO,
            ):
                break
            active = orm_session.turno_corrente_player
            if active is None or not active.is_bot:
                break
            turn_results = self.run_ai_turn(session_id)
            all_results.extend(turn_results)
            if not turn_results:
                break
        return all_results

    # ------------------------------------------------------------------
    # Internal ORM <-> Domain persistence bridge
    # ------------------------------------------------------------------

    def _get_locked_session(self, session_id: UUID | str) -> GameSessionModel:
        return (
            GameSessionModel.objects.select_for_update()
            .select_related("lobby", "turno_corrente_player", "winner")
            .get(pk=session_id)
        )

    def _execute_single_command(
        self,
        session_id: UUID | str,
        player_id: int,
        command: MoveCommand,
    ) -> MoveResult:
        orm_session = self._get_locked_session(session_id)
        domain_session, orm_players, orm_ts_map = self._load_domain_session(orm_session)

        acting = domain_session.active_player
        phase_before = domain_session.current_phase.get_phase_name()
        turn_before = domain_session.turn_number

        result = domain_session.execute_action(player_id, command, self.engine)
        if result.success:
            log_entry = self._format_log(
                domain_session, acting, phase_before, result, turn_override=turn_before
            )
            self._persist_domain_session(
                orm_session, domain_session, orm_players, orm_ts_map, [log_entry]
            )
        return result

    def _load_domain_session(
        self,
        orm_session: GameSessionModel,
    ) -> tuple[
        DomainGameSession,
        dict[int, GamePlayerModel],
        dict[str, TerritoryStateModel],
    ]:
        # Load players
        orm_players_list = list(
            orm_session.players.select_related("user", "missione_segreta")
            .order_by("ordine_turno")
        )
        orm_players = {p.id: p for p in orm_players_list}

        # Load player cards
        player_cards_qs = PlayerCardModel.objects.filter(
            game_player__session=orm_session
        ).select_related("card", "card__territory")

        hands_by_player: dict[int, list[DomainCard]] = {p.id: [] for p in orm_players_list}
        discard_pile: list[DomainCard] = []
        used_card_ids: set[int] = set()

        for pc in player_cards_qs:
            d_card = DomainCard(
                id=pc.card_id,
                symbol=pc.card.tipo_simbolo,
                territory_code=pc.card.territory.codice_svg if pc.card.territory else None,
            )
            used_card_ids.add(pc.card_id)
            if pc.is_used:
                discard_pile.append(d_card)
            else:
                hands_by_player[pc.game_player_id].append(d_card)

        # Remaining cards form the draw deck
        deck: list[DomainCard] = []
        for card_obj in CardModel.objects.select_related("territory").all():
            if card_obj.id not in used_card_ids:
                deck.append(
                    DomainCard(
                        id=card_obj.id,
                        symbol=card_obj.tipo_simbolo,
                        territory_code=card_obj.territory.codice_svg if card_obj.territory else None,
                    )
                )
        self.rng.shuffle(deck)

        domain_players: list[DomainGamePlayer] = []
        domain_players_by_id: dict[int, DomainGamePlayer] = {}
        active_index = 0

        for idx, gp in enumerate(orm_players_list):
            if orm_session.turno_corrente_player_id == gp.id:
                active_index = idx

            d_mission = None
            if gp.missione_segreta is not None:
                d_mission = DomainSecretMission(
                    codice=gp.missione_segreta.codice,
                    descrizione=gp.missione_segreta.descrizione,
                    tipo_obiettivo=gp.missione_segreta.tipo_obiettivo,
                    parametri_json=dict(gp.missione_segreta.parametri_json or {}),
                )

            label = self._player_label(gp)
            if gp.is_bot:
                d_player: DomainGamePlayer = AIBotPlayer(
                    id=gp.id,
                    display_name=label,
                    color_armata=gp.colore_armata,
                    available_troops=gp.armate_riserva,
                    ordine_turno=gp.ordine_turno,
                    bot_difficulty=gp.bot_difficulty or "MEDIO",
                    heuristic=AIBotHeuristic(
                        difficulty=gp.bot_difficulty or "MEDIO",
                        engine=self.engine,
                        rng=self.rng,
                    ),
                    secret_mission=d_mission,
                    hand_cards=hands_by_player[gp.id],
                    is_eliminated=gp.is_eliminated,
                    eliminated_by_player_id=gp.eliminated_by_id,
                )
            else:
                d_player = HumanPlayer(
                    id=gp.id,
                    display_name=label,
                    color_armata=gp.colore_armata,
                    available_troops=gp.armate_riserva,
                    ordine_turno=gp.ordine_turno,
                    user_id=gp.user_id,
                    secret_mission=d_mission,
                    hand_cards=hands_by_player[gp.id],
                    is_eliminated=gp.is_eliminated,
                    eliminated_by_player_id=gp.eliminated_by_id,
                )

            domain_players.append(d_player)
            domain_players_by_id[gp.id] = d_player

        # Load map graph
        adjacencies_map: dict[str, set[str]] = {}
        for adj in TerritoryAdjacencyModel.objects.select_related(
            "territory_a", "territory_b"
        ).all():
            code_a = adj.territory_a.codice_svg
            code_b = adj.territory_b.codice_svg
            adjacencies_map.setdefault(code_a, set()).add(code_b)
            adjacencies_map.setdefault(code_b, set()).add(code_a)

        orm_ts_list = list(
            orm_session.territory_states.select_related(
                "territory", "territory__continent"
            ).all()
        )
        orm_ts_map: dict[str, TerritoryStateModel] = {}
        domain_ts_map: dict[str, DomainTerritoryState] = {}
        continent_codes: dict[str, set[str]] = {}
        continent_bonuses: dict[str, int] = {}

        for orm_ts in orm_ts_list:
            code = orm_ts.territory.codice_svg
            orm_ts_map[code] = orm_ts
            cont_name = orm_ts.territory.continent.nome
            continent_codes.setdefault(cont_name, set()).add(code)
            continent_bonuses[cont_name] = orm_ts.territory.continent.bonus_armate

            d_terr = DomainTerritory(
                name=orm_ts.territory.nome,
                code=code,
                adjacencies=frozenset(adjacencies_map.get(code, set())),
            )
            domain_ts_map[code] = DomainTerritoryState(
                territory=d_terr,
                owner=domain_players_by_id[orm_ts.owner_player_id],
                armate_presenti=orm_ts.armate_presenti,
            )

        domain_continents = {
            name: DomainContinent(
                name=name,
                bonus_armate=continent_bonuses[name],
                territory_codes=frozenset(codes),
            )
            for name, codes in continent_codes.items()
        }

        board = MapBoard(
            continents=domain_continents,
            territory_states=domain_ts_map,
        )

        winner = (
            domain_players_by_id.get(orm_session.winner_id)
            if orm_session.winner_id
            else None
        )

        domain_session = DomainGameSession(
            session_id=orm_session.id,
            board=board,
            players=domain_players,
            mode_strategy=get_game_mode_strategy(orm_session.modalita),
            current_phase=phase_state_from_name(orm_session.stato, orm_session.fase_turno),
            status=orm_session.stato,
            turn_number=orm_session.numero_turno,
            active_player_index=active_index,
            deck=deck,
            discard_pile=discard_pile,
            conquered_this_turn=orm_session.conquered_this_turn,
            winner=winner,
        )

        return domain_session, orm_players, orm_ts_map

    def _persist_domain_session(
        self,
        orm_session: GameSessionModel,
        domain_session: DomainGameSession,
        orm_players: dict[int, GamePlayerModel],
        orm_ts_map: dict[str, TerritoryStateModel],
        new_logs: list[dict[str, Any]],
    ) -> None:
        # 1. Territory states
        ts_to_update: list[TerritoryStateModel] = []
        for code, d_ts in domain_session.board.territory_states.items():
            orm_ts = orm_ts_map[code]
            if (
                orm_ts.owner_player_id != d_ts.owner.id
                or orm_ts.armate_presenti != d_ts.armate_presenti
            ):
                orm_ts.owner_player_id = d_ts.owner.id
                orm_ts.armate_presenti = d_ts.armate_presenti
                ts_to_update.append(orm_ts)
        if ts_to_update:
            TerritoryStateModel.objects.bulk_update(
                ts_to_update, ["owner_player_id", "armate_presenti"]
            )

        # 2. Players
        players_to_update: list[GamePlayerModel] = []
        for d_p in domain_session.players:
            orm_p = orm_players[int(d_p.id)]
            if (
                orm_p.armate_riserva != d_p.available_troops
                or orm_p.is_eliminated != d_p.is_eliminated
                or orm_p.eliminated_by_id != d_p.eliminated_by_player_id
            ):
                orm_p.armate_riserva = d_p.available_troops
                orm_p.is_eliminated = d_p.is_eliminated
                orm_p.eliminated_by_id = d_p.eliminated_by_player_id
                players_to_update.append(orm_p)
        if players_to_update:
            GamePlayerModel.objects.bulk_update(
                players_to_update,
                ["armate_riserva", "is_eliminated", "eliminated_by_id"],
            )

        # 3. Sync PlayerCards (hands + discard pile)
        PlayerCardModel.objects.filter(game_player__session=orm_session).delete()
        cards_to_create: list[PlayerCardModel] = []
        for d_p in domain_session.players:
            for d_card in d_p.hand_cards:
                cards_to_create.append(
                    PlayerCardModel(
                        game_player_id=int(d_p.id),
                        card_id=d_card.id,
                        is_used=False,
                    )
                )
        if domain_session.discard_pile and domain_session.players:
            # Attach discarded cards to first player with is_used=True
            holder_id = int(domain_session.players[0].id)
            for d_card in domain_session.discard_pile:
                cards_to_create.append(
                    PlayerCardModel(
                        game_player_id=holder_id,
                        card_id=d_card.id,
                        is_used=True,
                    )
                )
        if cards_to_create:
            PlayerCardModel.objects.bulk_create(cards_to_create)

        # 4. GameSession
        phase_name = domain_session.current_phase.get_phase_name()
        valid_db_phases = {
            GameSessionModel.FaseTurno.RINFORZO,
            GameSessionModel.FaseTurno.ATTACCO,
            GameSessionModel.FaseTurno.SPOSTAMENTO,
        }
        orm_session.stato = domain_session.status
        orm_session.fase_turno = (
            phase_name
            if phase_name in valid_db_phases
            else GameSessionModel.FaseTurno.RINFORZO
        )
        orm_session.turno_corrente_player_id = int(domain_session.active_player.id)
        orm_session.numero_turno = domain_session.turn_number
        orm_session.conquered_this_turn = domain_session.conquered_this_turn

        if domain_session.winner is not None:
            orm_session.winner_id = int(domain_session.winner.id)
            if orm_session.ended_at is None:
                orm_session.ended_at = timezone.now()
            orm_session.lobby.stato = Lobby.Stato.CHIUSA
            orm_session.lobby.save(update_fields=["stato"])

        existing_log = list(orm_session.action_log or [])
        existing_log.extend(new_logs)
        if len(existing_log) > MAX_ACTION_LOG_ENTRIES:
            existing_log = existing_log[-MAX_ACTION_LOG_ENTRIES:]
        orm_session.action_log = existing_log

        orm_session.save(
            update_fields=[
                "stato",
                "fase_turno",
                "turno_corrente_player",
                "numero_turno",
                "conquered_this_turn",
                "winner",
                "ended_at",
                "action_log",
            ]
        )

        if domain_session.winner is not None:
            from Accounts.models import record_match_results

            record_match_results(orm_session)

    # ------------------------------------------------------------------
    # Formatting helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _player_label(gp: GamePlayerModel) -> str:
        if gp.is_bot:
            return f"Bot {gp.colore_armata.title()} ({gp.bot_difficulty or 'MEDIO'})"
        if gp.user is not None:
            return gp.user.username
        return f"Giocatore {gp.ordine_turno}"

    @staticmethod
    def _format_log(
        domain_session: DomainGameSession,
        acting: DomainGamePlayer,
        phase_name: str,
        result: MoveResult,
        turn_override: int | None = None,
    ) -> dict[str, Any]:
        turn = turn_override if turn_override is not None else domain_session.turn_number
        et = result.event_type
        p = result.payload

        if et == "troops_deployed" and "card_ids" in p:
            msg = f"{acting.display_name} scambia un tris di carte (+{p.get('added_count', 0)} armate)."
        elif et == "troops_deployed":
            msg = (
                f"{acting.display_name} piazza {p.get('added_count', 1)} armate su "
                f"{p.get('territory_id')} (totale: {p.get('new_troop_count')})."
            )
        elif et == "attack_result" and result.combat_outcome is not None:
            co = result.combat_outcome
            conq = " — CONQUISTATO!" if co.conquered else ""
            msg = (
                f"{acting.display_name} attacca {co.to_territory} da {co.from_territory} "
                f"(dadi {co.attacker_dice} vs {co.defender_dice}, perdite -{co.attacker_losses}/-{co.defender_losses}){conq}"
            )
        elif et == "fortify_result":
            msg = (
                f"{acting.display_name} sposta {p.get('moved_count')} armate da "
                f"{p.get('from_territory')} a {p.get('to_territory')}."
            )
        elif et == "phase_changed":
            msg = f"{acting.display_name} passa da {p.get('from_phase')} a {p.get('to_phase')}."
        elif et == "turn_ended":
            msg = f"{acting.display_name} termina il turno."
        else:
            msg = f"{acting.display_name}: {et}"

        if result.winner is not None:
            msg += f" 🏆 VITTORIA di {result.winner.display_name}!"

        return {
            "turn": turn,
            "phase": phase_name,
            "player": acting.display_name,
            "color": acting.color_armata,
            "event_type": et,
            "message": msg,
            "details": p,
        }
