from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    from GameCore.domain.ai_bot import AIBotHeuristic
    from GameCore.domain.states import TurnPhaseState
    from GameCore.domain.strategies import GameModeStrategy


class Territory:
    def __init__(self, name: str, code: str, adjacencies: frozenset[str]):
        self.name = name
        self.code = code
        self.adjacencies = adjacencies


class TerritoryState:
    def __init__(self, territory: Territory, owner: GamePlayer, armate_presenti: int):
        self.territory = territory
        self.owner = owner
        self.armate_presenti = armate_presenti

    def add_armate(self, amount: int):
        if amount > 0:
            self.armate_presenti += amount
        else:
            raise ValueError(f"Cannot add {amount} armate to {self.armate_presenti} present")

    def remove_armate(self, amount: int):
        if amount > 0 and self.armate_presenti >= amount:
            self.armate_presenti -= amount
        else:
            raise ValueError(f"Cannot remove {amount} armate from {self.armate_presenti} present")


class Continent:
    def __init__(self, name: str, bonus_armate: int, territory_codes: frozenset[str]):
        self.name = name
        self.bonus_armate = bonus_armate
        self.territory_codes = territory_codes


class MapBoard:
    def __init__(self, continents: dict[str, Continent], territory_states: dict[str, TerritoryState]):
        self.continents = continents
        self.territory_states = territory_states

    def get_territory_state(self, code: str) -> TerritoryState:
        if code not in self.territory_states:
            raise KeyError(f"Territorio sconosciuto: {code}")
        return self.territory_states[code]

    def are_adjacent(self, code_a: str, code_b: str) -> bool:
        state_a = self.get_territory_state(code_a)
        return code_b in state_a.territory.adjacencies

    def get_player_territories(self, player_id: int | UUID) -> list[TerritoryState]:
        return [
            ts for ts in self.territory_states.values()
            if ts.owner is not None and ts.owner.id == player_id
        ]

    def controls_continent(self, player_id: int | UUID, continent_name: str) -> bool:
        continent = self.continents[continent_name]
        for code in continent.territory_codes:
            ts = self.territory_states[code]
            if ts.owner is None or ts.owner.id != player_id:
                return False
        return True

    def get_continent_bonus(self, player_id: int | UUID) -> int:
        bonus = 0
        for name, continent in self.continents.items():
            if self.controls_continent(player_id, name):
                bonus += continent.bonus_armate
        return bonus

    def are_connected_by_owner(self, start_code: str, end_code: str, player_id: int | UUID) -> bool:
        if start_code == end_code:
            return False

        start_state = self.get_territory_state(start_code)
        end_state = self.get_territory_state(end_code)
        if start_state.owner is None or end_state.owner is None:
            return False
        if start_state.owner.id != player_id or end_state.owner.id != player_id:
            return False

        visited = {start_code}
        queue = deque([start_code])

        while queue:
            current_code = queue.popleft()
            for neighbor_code in self.territory_states[current_code].territory.adjacencies:
                if neighbor_code == end_code:
                    return True
                if neighbor_code in visited:
                    continue
                neighbor_state = self.territory_states[neighbor_code]
                if neighbor_state.owner is not None and neighbor_state.owner.id == player_id:
                    visited.add(neighbor_code)
                    queue.append(neighbor_code)

        return False


class Card:
    def __init__(self, id: int, symbol: str, territory_code: str | None):
        self.id = id
        self.symbol = symbol
        self.territory_code = territory_code


class SecretMission:
    def __init__(self, codice: str, descrizione: str, tipo_obiettivo: str, parametri_json: dict):
        self.codice = codice
        self.descrizione = descrizione
        self.tipo_obiettivo = tipo_obiettivo
        self.parametri_json = parametri_json


class GamePlayer(ABC):
    is_bot: bool = False

    def __init__(self, id: int | UUID, display_name: str, color_armata: str, available_troops: int, ordine_turno: int,
                 secret_mission: SecretMission | None = None, hand_cards: list[Card] | None = None,
                 is_eliminated: bool = False, eliminated_by_player_id: int | UUID | None = None):
        self.id = id
        self.display_name = display_name
        self.color_armata = color_armata
        self.available_troops = available_troops
        self.ordine_turno = ordine_turno
        self.secret_mission = secret_mission
        self.hand_cards = list(hand_cards) if hand_cards is not None else []
        self.is_eliminated = is_eliminated
        self.eliminated_by_player_id = eliminated_by_player_id

    @abstractmethod
    def take_turn(self, session: GameSession) -> MoveCommand:
        pass


class HumanPlayer(GamePlayer):
    is_bot: bool = False

    def __init__(self, id: int | UUID, display_name: str, color_armata: str, available_troops: int, ordine_turno: int,
                 user_id: int | None = None, secret_mission: SecretMission | None = None,
                 hand_cards: list[Card] | None = None, is_eliminated: bool = False,
                 eliminated_by_player_id: int | UUID | None = None):
        super().__init__(id, display_name, color_armata, available_troops, ordine_turno,
                         secret_mission, hand_cards, is_eliminated, eliminated_by_player_id)
        self.user_id = user_id

    def take_turn(self, session: GameSession) -> MoveCommand:
        raise NotImplementedError("Le mosse di HumanPlayer arrivano via WebSocket.")


class AIBotPlayer(GamePlayer):
    is_bot: bool = True

    def __init__(self, id: int | UUID, display_name: str, color_armata: str, available_troops: int, ordine_turno: int,
                 bot_difficulty: str = "MEDIO", heuristic: AIBotHeuristic | None = None,
                 secret_mission: SecretMission | None = None, hand_cards: list[Card] | None = None,
                 is_eliminated: bool = False, eliminated_by_player_id: int | UUID | None = None):
        super().__init__(id, display_name, color_armata, available_troops, ordine_turno,
                         secret_mission, hand_cards, is_eliminated, eliminated_by_player_id)
        self.bot_difficulty = bot_difficulty
        self.heuristic = heuristic

    def take_turn(self, session: GameSession) -> MoveCommand:
        if self.heuristic is None:
            raise RuntimeError(f"Nessuna euristica AI configurata per {self.display_name}")

        phase_name = session.current_phase.get_phase_name()
        if phase_name == "RINFORZO":
            return self.heuristic.choose_deploy(session, self)
        if phase_name == "ATTACCO":
            return self.heuristic.choose_attack(session, self)
        if phase_name == "SPOSTAMENTO":
            return self.heuristic.choose_fortify(session, self)
        return MoveCommand("end_phase", sender_type="AI_BOT")


class MoveCommand:
    def __init__(self, action_type: str, payload: dict[str, Any] | None = None, sender_type: str = "HUMAN"):
        self.action_type = action_type
        self.payload = dict(payload) if payload is not None else {}
        self.sender_type = sender_type


class CombatOutcome:
    def __init__(self, from_territory: str, to_territory: str, attacker_dice: list[int], defender_dice: list[int],
                 attacker_losses: int, defender_losses: int, conquered: bool, new_owner_id: int | UUID,
                 from_troops: int, to_troops: int, eliminated_player_id: int | UUID | None = None):
        self.from_territory = from_territory
        self.to_territory = to_territory
        self.attacker_dice = attacker_dice
        self.defender_dice = defender_dice
        self.attacker_losses = attacker_losses
        self.defender_losses = defender_losses
        self.conquered = conquered
        self.new_owner_id = new_owner_id
        self.from_troops = from_troops
        self.to_troops = to_troops
        self.eliminated_player_id = eliminated_player_id


class MoveResult:
    def __init__(self, success: bool, event_type: str, payload: dict[str, Any] | None = None,
                 error_code: str | None = None, error_message: str | None = None,
                 combat_outcome: CombatOutcome | None = None, drawn_card: Card | None = None,
                 winner: GamePlayer | None = None, phase_changed: bool = False):
        self.success = success
        self.event_type = event_type
        self.payload = dict(payload) if payload is not None else {}
        self.error_code = error_code
        self.error_message = error_message
        self.combat_outcome = combat_outcome
        self.drawn_card = drawn_card
        self.winner = winner
        self.phase_changed = phase_changed

    @classmethod
    def fail(cls, code: str, message: str) -> MoveResult:
        return cls(False, "error", error_code=code, error_message=message)


class GameSession:
    def __init__(self, session_id: UUID, board: MapBoard, players: list[GamePlayer],
                 mode_strategy: GameModeStrategy, current_phase: TurnPhaseState,
                 status: str = "SETUP", turn_number: int = 1, active_player_index: int = 0,
                 deck: list[Card] | None = None, discard_pile: list[Card] | None = None,
                 conquered_this_turn: bool = False, winner: GamePlayer | None = None):
        self.session_id = session_id
        self.board = board
        self.players = sorted(players, key=lambda p: p.ordine_turno)
        self.mode_strategy = mode_strategy
        self.current_phase = current_phase
        self.status = status
        self.turn_number = turn_number
        self.active_player_index = active_player_index
        self.deck = list(deck) if deck is not None else []
        self.discard_pile = list(discard_pile) if discard_pile is not None else []
        self.conquered_this_turn = conquered_this_turn
        self.winner = winner

    @property
    def active_player(self) -> GamePlayer:
        return self.players[self.active_player_index]

    def get_player(self, player_id: int | UUID) -> GamePlayer | None:
        for player in self.players:
            if player.id == player_id:
                return player
        return None

    def transition_to(self, next_state: TurnPhaseState):
        self.current_phase = next_state

    def draw_card(self) -> Card | None:
        if not self.deck and self.discard_pile:
            self.deck = list(self.discard_pile)
            self.discard_pile.clear()
        if not self.deck:
            return None
        return self.deck.pop()

    def advance_to_next_player(self) -> GamePlayer:
        total = len(self.players)
        for step in range(1, total + 1):
            raw_idx = self.active_player_index + step
            candidate_idx = raw_idx % total
            candidate = self.players[candidate_idx]
            if not candidate.is_eliminated:
                if raw_idx >= total:
                    self.turn_number += 1
                self.active_player_index = candidate_idx
                self.conquered_this_turn = False
                return candidate
        raise RuntimeError("Nessun giocatore attivo rimasto nella sessione")

    def check_victory(self, player: GamePlayer | None = None) -> GamePlayer | None:
        target = player or self.active_player
        if self.mode_strategy.is_victory_met(self, target):
            return target
        return None

    def execute_action(self, player_id: int | UUID, command: MoveCommand, engine: RuleEngine) -> MoveResult:
        if self.status != "IN_CORSO":
            return MoveResult.fail("SESSION_NOT_ACTIVE", "La partita non è in corso")

        acting_player = self.active_player
        if acting_player.id != player_id:
            return MoveResult.fail("NOT_YOUR_TURN", "Non è il tuo turno")

        result = self.current_phase.handle_action(self, engine, command)
        if not result.success:
            return result

        winner = self.check_victory(acting_player)
        if winner is not None:
            self.status = "TERMINATA"
            self.winner = winner
            result.winner = winner

        return result
