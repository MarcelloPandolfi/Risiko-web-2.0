from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from GameCore.domain.rule_engine import MoveCommand, MoveResult

if TYPE_CHECKING:
    from GameCore.domain.rule_engine import GameSession, RuleEngine


class TurnPhaseState(ABC):
    """State Pattern interface for turn phases in Risk Web 2.0."""

    @abstractmethod
    def get_phase_name(self) -> str:
        pass

    @abstractmethod
    def handle_action(
        self,
        session: GameSession,
        engine: RuleEngine,
        command: MoveCommand,
    ) -> MoveResult:
        pass


class SetupPhaseState(TurnPhaseState):
    """Initial troop placement phase before Turn 1 begins."""

    def get_phase_name(self) -> str:
        return "SETUP"

    def handle_action(
        self,
        session: GameSession,
        engine: RuleEngine,
        command: MoveCommand,
    ) -> MoveResult:
        action = command.action_type
        if action not in ("deploy_troops", "place_troops"):
            return MoveResult.fail(
                "INVALID_PHASE_ACTION",
                f"Azione '{action}' non consentita nella fase di SETUP",
            )

        player = session.active_player
        territory_code = (
            command.payload.get("territory_code")
            or command.payload.get("territory_id")
        )
        qty = int(command.payload.get("count", command.payload.get("qty", 1)))

        if qty > 3:
            return MoveResult.fail(
                "SETUP_MAX_DEPLOY_EXCEEDED",
                "In fase di setup puoi piazzare al massimo 3 armate per turno",
            )

        if not territory_code:
            return MoveResult.fail("MISSING_TERRITORY", "Territorio non specificato")

        try:
            territory_state = session.board.get_territory_state(territory_code)
        except KeyError:
            return MoveResult.fail("UNKNOWN_TERRITORY", f"Territorio sconosciuto: {territory_code}")

        result = engine.apply_deploy(
            session,
            player,
            territory_state,
            qty,
            max_qty=min(3, player.available_troops),
        )
        if not result.success:
            return result

        # Check if all players have finished placing initial troops
        remaining_any = any(p.available_troops > 0 for p in session.players)
        if not remaining_any:
            session.status = "IN_CORSO"
            # Start Turn 1 with the first non-eliminated player
            for idx, candidate in enumerate(session.players):
                if not candidate.is_eliminated:
                    session.active_player_index = idx
                    break
            first_player = session.active_player
            reinforcements = engine.calculate_reinforcements(session, first_player)
            first_player.available_troops += reinforcements
            session.transition_to(ReinforcePhaseState())
            result.phase_changed = True
            result.payload["next_phase"] = "RINFORZO"
            result.payload["next_player_id"] = first_player.id
            result.payload["reinforcements"] = reinforcements
        else:
            next_player = session.advance_to_next_player_setup()
            result.payload["next_player_id"] = next_player.id

        return result


class ReinforcePhaseState(TurnPhaseState):
    """Reinforcement phase: trade cards and deploy available troops."""

    def get_phase_name(self) -> str:
        return "RINFORZO"

    def handle_action(
        self,
        session: GameSession,
        engine: RuleEngine,
        command: MoveCommand,
    ) -> MoveResult:
        action = command.action_type
        player = session.active_player

        if action in ("play_cards", "trade_cards"):
            card_ids = command.payload.get("card_ids", [])
            return engine.apply_play_cards(session, player, list(card_ids))

        if action in ("deploy_troops", "place_troops"):
            if engine.must_trade_cards(player) and engine.get_valid_card_sets(player):
                return MoveResult.fail(
                    "MUST_TRADE_CARDS",
                    "Hai 5 o più carte: devi scambiare un tris prima di piazzare armate",
                )

            territory_code = (
                command.payload.get("territory_code")
                or command.payload.get("territory_id")
            )
            qty = int(command.payload.get("count", command.payload.get("qty", 1)))

            if not territory_code:
                return MoveResult.fail("MISSING_TERRITORY", "Territorio non specificato")

            try:
                territory_state = session.board.get_territory_state(territory_code)
            except KeyError:
                return MoveResult.fail("UNKNOWN_TERRITORY", f"Territorio sconosciuto: {territory_code}")

            return engine.apply_deploy(session, player, territory_state, qty)

        if action == "end_phase":
            if engine.must_trade_cards(player) and engine.get_valid_card_sets(player):
                return MoveResult.fail(
                    "MUST_TRADE_CARDS",
                    "Devi scambiare un tris prima di concludere la fase di rinforzo",
                )
            if player.available_troops > 0:
                return MoveResult.fail(
                    "TROOPS_REMAINING",
                    f"Devi piazzare ancora {player.available_troops} armate di rinforzo",
                )

            session.transition_to(AttackPhaseState())
            return MoveResult(
                True,
                "phase_changed",
                payload={
                    "player_id": player.id,
                    "from_phase": "RINFORZO",
                    "to_phase": "ATTACCO",
                },
                phase_changed=True,
            )

        return MoveResult.fail(
            "INVALID_PHASE_ACTION",
            f"Azione '{action}' non consentita nella fase di RINFORZO",
        )


class AttackPhaseState(TurnPhaseState):
    """Attack phase: declare attacks against adjacent enemy territories."""

    def get_phase_name(self) -> str:
        return "ATTACCO"

    def handle_action(
        self,
        session: GameSession,
        engine: RuleEngine,
        command: MoveCommand,
    ) -> MoveResult:
        action = command.action_type
        player = session.active_player

        if action == "attack":
            from_code = (
                command.payload.get("from_territory")
                or command.payload.get("from_code")
            )
            to_code = (
                command.payload.get("to_territory")
                or command.payload.get("to_code")
            )
            if not from_code or not to_code:
                return MoveResult.fail(
                    "MISSING_TERRITORY",
                    "Specificare territorio attaccante e territorio difensore",
                )

            try:
                attacker_state = session.board.get_territory_state(from_code)
                defender_state = session.board.get_territory_state(to_code)
            except KeyError as exc:
                return MoveResult.fail("UNKNOWN_TERRITORY", str(exc))

            raw_dice = command.payload.get("dice_count", command.payload.get("dice"))
            if raw_dice is None:
                dice_count = min(3, max(1, attacker_state.armate_presenti - 1))
            else:
                dice_count = int(raw_dice)

            result = engine.resolve_attack(session, attacker_state, defender_state, dice_count)
            if not result.success:
                return result

            # Optional extra post-conquest troop movement
            requested_move = command.payload.get("move_troops")
            if (
                result.combat_outcome
                and result.combat_outcome.conquered
                and requested_move is not None
            ):
                requested_move = int(requested_move)
                already_moved = defender_state.armate_presenti
                max_extra = max(0, attacker_state.armate_presenti - 1)
                extra = min(requested_move - already_moved, max_extra)
                if extra > 0:
                    attacker_state.remove_armate(extra)
                    defender_state.add_armate(extra)
                    result.combat_outcome.from_troops = attacker_state.armate_presenti
                    result.combat_outcome.to_troops = defender_state.armate_presenti
                    result.payload["from_troops"] = attacker_state.armate_presenti
                    result.payload["to_troops"] = defender_state.armate_presenti

            return result

        if action == "end_phase":
            session.transition_to(FortifyPhaseState())
            return MoveResult(
                True,
                "phase_changed",
                payload={
                    "player_id": player.id,
                    "from_phase": "ATTACCO",
                    "to_phase": "SPOSTAMENTO",
                },
                phase_changed=True,
            )

        return MoveResult.fail(
            "INVALID_PHASE_ACTION",
            f"Azione '{action}' non consentita nella fase di ATTACCO",
        )


class FortifyPhaseState(TurnPhaseState):
    """Fortify (strategic move) phase: at most one move, then end of turn."""

    def get_phase_name(self) -> str:
        return "SPOSTAMENTO"

    def _complete_turn(
        self,
        session: GameSession,
        engine: RuleEngine,
        base_result: MoveResult | None = None,
    ) -> MoveResult:
        ending_player = session.active_player
        drawn_card = None
        if session.conquered_this_turn:
            drawn_card = session.draw_card()
            if drawn_card is not None:
                ending_player.hand_cards.append(drawn_card)

        next_player = session.advance_to_next_player()
        reinforcements = engine.calculate_reinforcements(session, next_player)
        next_player.available_troops += reinforcements
        session.transition_to(ReinforcePhaseState())

        turn_payload = {
            "previous_player_id": ending_player.id,
            "next_player_id": next_player.id,
            "from_phase": "SPOSTAMENTO",
            "to_phase": "RINFORZO",
            "turn_number": session.turn_number,
            "reinforcements": reinforcements,
            "drawn_card_id": drawn_card.id if drawn_card else None,
        }

        if base_result is not None:
            base_result.payload.update(turn_payload)
            base_result.drawn_card = drawn_card
            base_result.phase_changed = True
            return base_result

        return MoveResult(
            True,
            "turn_ended",
            payload=turn_payload,
            drawn_card=drawn_card,
            phase_changed=True,
        )

    def handle_action(
        self,
        session: GameSession,
        engine: RuleEngine,
        command: MoveCommand,
    ) -> MoveResult:
        action = command.action_type

        if action == "fortify":
            from_code = (
                command.payload.get("from_territory")
                or command.payload.get("from_code")
            )
            to_code = (
                command.payload.get("to_territory")
                or command.payload.get("to_code")
            )
            qty = int(command.payload.get("count", command.payload.get("qty", 1)))

            if not from_code or not to_code:
                return MoveResult.fail(
                    "MISSING_TERRITORY",
                    "Specificare territorio di origine e destinazione",
                )

            try:
                from_state = session.board.get_territory_state(from_code)
                to_state = session.board.get_territory_state(to_code)
            except KeyError as exc:
                return MoveResult.fail("UNKNOWN_TERRITORY", str(exc))

            result = engine.apply_fortify(session, from_state, to_state, qty)
            if not result.success:
                return result

            if session.check_victory(session.active_player) is not None:
                return result

            return self._complete_turn(session, engine, base_result=result)

        if action in ("end_phase", "end_turn"):
            return self._complete_turn(session, engine)

        return MoveResult.fail(
            "INVALID_PHASE_ACTION",
            f"Azione '{action}' non consentita nella fase di SPOSTAMENTO",
        )


class FinishedPhaseState(TurnPhaseState):
    """Terminal state once a match has a winner."""

    def get_phase_name(self) -> str:
        return "TERMINATA"

    def handle_action(
        self,
        session: GameSession,
        engine: RuleEngine,
        command: MoveCommand,
    ) -> MoveResult:
        return MoveResult.fail("GAME_OVER", "La partita è già terminata")


def phase_state_from_name(status: str, fase_turno: str) -> TurnPhaseState:
    """Reconstruct the appropriate TurnPhaseState from persisted status & phase."""
    if status == "TERMINATA":
        return FinishedPhaseState()
    if status == "SETUP":
        return SetupPhaseState()
    mapping: dict[str, type[TurnPhaseState]] = {
        "RINFORZO": ReinforcePhaseState,
        "ATTACCO": AttackPhaseState,
        "SPOSTAMENTO": FortifyPhaseState,
    }
    state_cls = mapping.get(fase_turno, ReinforcePhaseState)
    return state_cls()
