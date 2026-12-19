from __future__ import annotations

import random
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
        if phase_name == "SETUP":
            return self.heuristic.choose_setup_deploy(session, self)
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
            random.shuffle(self.deck)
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

    def advance_to_next_player_setup(self) -> GamePlayer:
        total = len(self.players)
        for step in range(1, total + 1):
            raw_idx = self.active_player_index + step
            candidate_idx = raw_idx % total
            candidate = self.players[candidate_idx]
            if candidate.available_troops > 0:
                self.active_player_index = candidate_idx
                return candidate
        raise RuntimeError("Nessun giocatore ha truppe disponibili, inizia la partita.")


    def check_victory(self, player: GamePlayer | None = None) -> GamePlayer | None:
        target = player or self.active_player
        if self.mode_strategy.is_victory_met(self, target):
            return target
        return None

    def execute_action(self, player_id: int | UUID, command: MoveCommand, engine: RuleEngine) -> MoveResult:
        if self.status != "IN_CORSO" and self.status != "SETUP":
            return MoveResult.fail("SESSION_NOT_ACTIVE", "La partita non è in corso")

        acting_player = self.active_player
        if acting_player.id != player_id:
            return MoveResult.fail("NOT_YOUR_TURN", "Non è il tuo turno")


        was_setup = (self.status == "SETUP")

        result = self.current_phase.handle_action(self, engine, command)
        if not result.success:
            return result

        if not was_setup and self.status == "IN_CORSO":
            winner = self.check_victory(acting_player)
            if winner is not None:
                from GameCore.domain.states import FinishedPhaseState

                self.status = "TERMINATA"
                self.winner = winner
                self.transition_to(FinishedPhaseState())
                result.winner = winner
                result.phase_changed = True

        return result

class RuleEngine:
    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()

    def get_initial_troops(self, num_players: int) -> int:
        initial_map = {
            2: 40,
            3: 35,
            4: 30,
            5: 25,
            6: 20,
        }
        if num_players not in initial_map:
            raise ValueError(f"Numero giocatori non valido: {num_players}")
        return initial_map[num_players]

    def calculate_reinforcements(self, session: GameSession, player: GamePlayer) -> int:
        territories = session.board.get_player_territories(player.id)
        bonus = session.board.get_continent_bonus(player.id)
        base_troops = max(len(territories) // 3, 3)
        return base_troops + bonus

    def validate_deploy(self, session: GameSession, player: GamePlayer, territory: TerritoryState,
                        qty: int, max_qty: int | None = None) -> bool:
        if player != session.active_player:
            return False
        if territory.owner != player:
            return False
        if qty < 1:
            return False
        if qty > player.available_troops:
            return False
        if max_qty is not None and qty > max_qty:
            return False
        return True

    def apply_deploy(self, session: GameSession, player: GamePlayer, territory: TerritoryState,
                     qty: int, max_qty: int | None = None) -> MoveResult:
        if not self.validate_deploy(session, player, territory, qty, max_qty):
            return MoveResult.fail("INVALID_DEPLOY", "Piazzamento armate non valido")

        player.available_troops -= qty
        territory.add_armate(qty)

        payload = {
            "player_id": player.id,
            "territory_id": territory.territory.code,
            "added_count": qty,
            "new_troop_count": territory.armate_presenti,
            "remaining_reserve": player.available_troops,
        }
        return MoveResult(True, "troops_deployed", payload=payload)

    def validate_card_set(self, cards: list[Card]) -> bool:
        if len(cards) != 3:
            return False

        seen_ids = set()
        jolly_count = 0
        standard_symbols = []

        for card in cards:
            if card.id in seen_ids:
                return False
            seen_ids.add(card.id)

            if card.symbol == "JOLLY":
                jolly_count += 1
            else:
                standard_symbols.append(card.symbol)

        unique_symbols = set(standard_symbols)

        if jolly_count == 0:
            if len(unique_symbols) == 1 or len(unique_symbols) == 3:
                return True
            return False

        if jolly_count == 1 and len(unique_symbols) == 1:
            return True

        if jolly_count == 2:
            return True

        return False

    def calculate_card_bonus(self, cards: list[Card]) -> int:
        if not self.validate_card_set(cards):
            raise ValueError("Combinazione di carte non valida")

        jolly_count = 0
        standard_symbols = []

        for card in cards:
            if card.symbol == "JOLLY":
                jolly_count += 1
            else:
                standard_symbols.append(card.symbol)

        if jolly_count >= 1:
            return 12

        unique_symbols = set(standard_symbols)
        if len(unique_symbols) == 3:
            return 10

        symbol = standard_symbols[0]
        if symbol == "CANNONE":
            return 4
        if symbol == "FANTE":
            return 6
        if symbol == "CAVALIERE":
            return 8

        raise ValueError(f"Simbolo carta sconosciuto: {symbol}")

    def must_trade_cards(self, player: GamePlayer) -> bool:
        return len(player.hand_cards) >= 5

    def apply_play_cards(self, session: GameSession, player: GamePlayer, card_ids: list[int]) -> MoveResult:
        if player != session.active_player:
            return MoveResult.fail("NOT_YOUR_TURN", "Non è il tuo turno")
        if len(card_ids) != 3 or len(set(card_ids)) != 3:
            return MoveResult.fail("INVALID_CARD_COUNT", "Devi selezionare 3 carte distinte")

        selected_cards = []
        for card_id in card_ids:
            found_card = None
            for hand_card in player.hand_cards:
                if hand_card.id == card_id:
                    found_card = hand_card
                    break
            if found_card is None:
                return MoveResult.fail("CARD_NOT_OWNED", "Una delle carte selezionate non è nella tua mano")
            selected_cards.append(found_card)

        if not self.validate_card_set(selected_cards):
            return MoveResult.fail("INVALID_CARD_SET", "Il tris selezionato non è valido")

        bonus_troops = self.calculate_card_bonus(selected_cards)
        player.available_troops += bonus_troops

        bonus_territories = []
        for card in selected_cards:
            if card.territory_code is not None:
                territory_state = session.board.get_territory_state(card.territory_code)
                if territory_state.owner == player:
                    territory_state.add_armate(2)
                    bonus_territories.append(card.territory_code)

        for card in selected_cards:
            player.hand_cards.remove(card)
            session.discard_pile.append(card)

        payload = {
            "player_id": player.id,
            "card_ids": list(card_ids),
            "added_count": bonus_troops,
            "bonus_territories": bonus_territories,
            "remaining_reserve": player.available_troops,
        }
        return MoveResult(True, "troops_deployed", payload=payload)

    def validate_attack(self, session: GameSession, attacker: TerritoryState, defender: TerritoryState,
                        dice_count: int) -> bool:
        if attacker == defender:
            return False
        if attacker.owner is None or defender.owner is None:
            return False
        if attacker.owner == defender.owner:
            return False
        if attacker.owner != session.active_player:
            return False
        if attacker.armate_presenti < 2:
            return False
        if defender.armate_presenti < 1:
            return False
        if dice_count < 1 or dice_count > 3:
            return False
        if dice_count > attacker.armate_presenti - 1:
            return False
        if not session.board.are_adjacent(attacker.territory.code, defender.territory.code):
            return False
        return True

    def roll_dice(self, dice_count_attacker: int, dice_count_defender: int) -> tuple[list[int], list[int], int, int]:
        attacker_losses = 0
        defender_losses = 0
        attacker_dice = []
        for _ in range(dice_count_attacker):
            attacker_dice.append(self.rng.randint(1, 6))
        defender_dice = []
        for _ in range(dice_count_defender):
            defender_dice.append(self.rng.randint(1, 6))

        attacker_dice.sort(reverse=True)
        defender_dice.sort(reverse=True)

        for i in range(min(dice_count_attacker, dice_count_defender)):
            if attacker_dice[i] > defender_dice[i]:
                defender_losses += 1
            else:
                attacker_losses += 1
        return attacker_dice, defender_dice, attacker_losses, defender_losses

    def resolve_attack(self, session: GameSession, attacker: TerritoryState, defender: TerritoryState,
                       dice_count: int) -> MoveResult:
        if not self.validate_attack(session, attacker, defender, dice_count):
            return MoveResult.fail("INVALID_ATTACK", "Mossa di attacco non valida")

        attacker_player = attacker.owner
        defender_player = defender.owner
        defender_dice_count = min(3, defender.armate_presenti)

        attacker_dice, defender_dice, attacker_losses, defender_losses = self.roll_dice(
            dice_count, defender_dice_count
        )

        if attacker_losses > 0:
            attacker.remove_armate(attacker_losses)
        if defender_losses > 0:
            defender.remove_armate(defender_losses)

        conquered = False
        eliminated_player_id = None

        if defender.armate_presenti == 0:
            conquered = True
            surviving_attackers = dice_count - attacker_losses
            movers = max(1, min(surviving_attackers, attacker.armate_presenti - 1))

            attacker.remove_armate(movers)
            defender.owner = attacker_player
            defender.add_armate(movers)
            session.conquered_this_turn = True

            remaining_territories = session.board.get_player_territories(defender_player.id)
            if len(remaining_territories) == 0:
                defender_player.is_eliminated = True
                defender_player.eliminated_by_player_id = attacker_player.id
                eliminated_player_id = defender_player.id

                for card in defender_player.hand_cards:
                    attacker_player.hand_cards.append(card)
                defender_player.hand_cards.clear()

        outcome = CombatOutcome(
            from_territory=attacker.territory.code,
            to_territory=defender.territory.code,
            attacker_dice=attacker_dice,
            defender_dice=defender_dice,
            attacker_losses=attacker_losses,
            defender_losses=defender_losses,
            conquered=conquered,
            new_owner_id=defender.owner.id,
            from_troops=attacker.armate_presenti,
            to_troops=defender.armate_presenti,
            eliminated_player_id=eliminated_player_id,
        )

        payload = {
            "attacker_id": attacker_player.id,
            "defender_id": defender_player.id,
            "from_territory": outcome.from_territory,
            "to_territory": outcome.to_territory,
            "attacker_dice": outcome.attacker_dice,
            "defender_dice": outcome.defender_dice,
            "attacker_losses": outcome.attacker_losses,
            "defender_losses": outcome.defender_losses,
            "conquered": outcome.conquered,
            "new_owner_id": outcome.new_owner_id,
            "from_troops": outcome.from_troops,
            "to_troops": outcome.to_troops,
            "eliminated_player_id": outcome.eliminated_player_id,
        }
        return MoveResult(True, "attack_result", payload=payload, combat_outcome=outcome)

    def validate_fortify(self, session: GameSession, from_territory: TerritoryState, to_territory: TerritoryState,
                         qty: int) -> bool:
        if from_territory == to_territory:
            return False
        if from_territory.owner != session.active_player:
            return False
        if from_territory.owner != to_territory.owner:
            return False
        if qty < 1:
            return False
        if qty > from_territory.armate_presenti - 1:
            return False
        if not session.board.are_connected_by_owner(
            from_territory.territory.code, to_territory.territory.code, session.active_player.id
        ):
            return False
        return True

    def apply_fortify(self, session: GameSession, from_territory: TerritoryState, to_territory: TerritoryState,
                      qty: int) -> MoveResult:
        if not self.validate_fortify(session, from_territory, to_territory, qty):
            return MoveResult.fail("INVALID_FORTIFY", "Spostamento strategico non valido")

        from_territory.remove_armate(qty)
        to_territory.add_armate(qty)

        payload = {
            "player_id": session.active_player.id,
            "from_territory": from_territory.territory.code,
            "to_territory": to_territory.territory.code,
            "moved_count": qty,
            "from_troops": from_territory.armate_presenti,
            "to_troops": to_territory.armate_presenti,
        }
        return MoveResult(True, "fortify_result", payload=payload)

    def get_valid_card_sets(self, player: GamePlayer) -> list[list[Card]]:
        valid_sets = []
        cards = player.hand_cards
        total = len(cards)

        for i in range(total):
            for j in range(i + 1, total):
                for k in range(j + 1, total):
                    candidate = [cards[i], cards[j], cards[k]]
                    if self.validate_card_set(candidate):
                        valid_sets.append(candidate)

        return valid_sets

    def get_legal_attacks(self, session: GameSession,
                          player: GamePlayer) -> list[tuple[TerritoryState, TerritoryState, int]]:
        legal_attacks = []
        owned_territories = session.board.get_player_territories(player.id)

        for src in owned_territories:
            if src.armate_presenti < 2:
                continue
            max_dice = min(3, src.armate_presenti - 1)
            for neighbor_code in src.territory.adjacencies:
                dst = session.board.get_territory_state(neighbor_code)
                if dst.owner is not None and dst.owner != player:
                    legal_attacks.append((src, dst, max_dice))

        return legal_attacks

    def get_legal_fortifies(self, session: GameSession,
                            player: GamePlayer) -> list[tuple[TerritoryState, TerritoryState, int]]:
        legal_fortifies = []
        owned_territories = session.board.get_player_territories(player.id)

        for src in owned_territories:
            if src.armate_presenti < 2:
                continue
            max_movable = src.armate_presenti - 1
            for dst in owned_territories:
                if src == dst:
                    continue
                if session.board.are_connected_by_owner(src.territory.code, dst.territory.code, player.id):
                    legal_fortifies.append((src, dst, max_movable))

        return legal_fortifies


