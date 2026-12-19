from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from GameCore.domain.rule_engine import GamePlayer, GameSession


class GameModeStrategy(ABC):
    """Strategy Pattern for victory condition evaluation."""

    @abstractmethod
    def is_victory_met(self, session: GameSession, player: GamePlayer) -> bool:
        pass

    @abstractmethod
    def get_victory_description(self, session: GameSession, player: GamePlayer) -> str:
        pass


class ConquistaTuttoStrategy(GameModeStrategy):
    """Classic world domination: control every territory or eliminate all opponents."""

    def is_victory_met(self, session: GameSession, player: GamePlayer) -> bool:
        if player.is_eliminated:
            return False
        total_territories = len(session.board.territory_states)
        owned = len(session.board.get_player_territories(player.id))
        if total_territories > 0 and owned == total_territories:
            return True
        active_opponents = [
            p for p in session.players
            if p.id != player.id and not p.is_eliminated
        ]
        return len(active_opponents) == 0

    def get_victory_description(self, session: GameSession, player: GamePlayer) -> str:
        return "CONQUISTA_TUTTO: Dominio mondiale completato"


class MissioneSegretaStrategy(GameModeStrategy):
    """Secret mission victory mode supporting all 12 standard Risiko missions."""

    def is_victory_met(self, session: GameSession, player: GamePlayer) -> bool:
        if player.is_eliminated:
            return False

        # Eliminating all opponents always wins
        active_opponents = [
            p for p in session.players
            if p.id != player.id and not p.is_eliminated
        ]
        if len(active_opponents) == 0:
            return True

        mission = player.secret_mission
        if mission is None:
            return ConquistaTuttoStrategy().is_victory_met(session, player)

        params = mission.parametri_json or {}
        tipo = mission.tipo_obiettivo

        if tipo == "CONQUISTA_CONTINENTI":
            required_continents = params.get("continents", [])
            extra_continents = int(params.get("extra_continents", 0))

            for cont_name in required_continents:
                if cont_name not in session.board.continents:
                    return False
                if not session.board.controls_continent(player.id, cont_name):
                    return False

            if extra_continents > 0:
                controlled_extra = 0
                required_set = set(required_continents)
                for cont_name in session.board.continents:
                    if cont_name not in required_set and session.board.controls_continent(player.id, cont_name):
                        controlled_extra += 1
                if controlled_extra < extra_continents:
                    return False

            return True

        if tipo == "CONQUISTA_TERRITORI":
            min_territories = int(params.get("min_territories", 24))
            min_troops = int(params.get("min_troops_per_territory", 1))
            owned = session.board.get_player_territories(player.id)
            qualifying = [ts for ts in owned if ts.armate_presenti >= min_troops]
            return len(qualifying) >= min_territories

        if tipo == "DISTRUGGI_ARMATA":
            target_color = params.get("target_color")
            fallback_territories = int(params.get("fallback_territories", 24))

            target_player = None
            for candidate in session.players:
                if candidate.color_armata == target_color:
                    target_player = candidate
                    break

            # Fallback to territory count if target color is self, absent, or killed by someone else
            if target_player is None or target_player.id == player.id:
                return len(session.board.get_player_territories(player.id)) >= fallback_territories

            if target_player.is_eliminated:
                if target_player.eliminated_by_player_id == player.id:
                    return True
                return len(session.board.get_player_territories(player.id)) >= fallback_territories

            return False

        return ConquistaTuttoStrategy().is_victory_met(session, player)

    def get_victory_description(self, session: GameSession, player: GamePlayer) -> str:
        if player.secret_mission is not None:
            return f"MISSIONE_SEGRETA: {player.secret_mission.descrizione}"
        return "MISSIONE_SEGRETA: Vittoria per eliminazione"


def get_game_mode_strategy(modalita: str) -> GameModeStrategy:
    """Factory returning the GameModeStrategy for a GameSession.modalita value."""
    if modalita == "MISSIONE_SEGRETA":
        return MissioneSegretaStrategy()
    return ConquistaTuttoStrategy()


@dataclass(frozen=True)
class AIStrategyProfile:
    """Heuristic weight profile for AIBotHeuristic (Strategy Pattern)."""

    name: str
    # Reinforce weights
    w_bsr: float
    w_frontier: float
    w_continent_progress: float
    w_mission: float
    # Attack weights & thresholds
    w_force_ratio: float
    w_target_value: float
    w_post_exposure_penalty: float
    alpha_complete_continent: float
    beta_break_continent: float
    gamma_mission_target: float
    delta_eliminate_player: float
    min_force_ratio: float
    attack_threshold: float
    max_attacks_per_turn: int
    # Card trade & fortify thresholds
    optional_card_trade_min_bonus: int
    fortify_threshold: float
    noise: float


DEFENSIVE_PROFILE = AIStrategyProfile(
    name="FACILE",
    w_bsr=1.8,
    w_frontier=1.0,
    w_continent_progress=0.4,
    w_mission=0.5,
    w_force_ratio=1.0,
    w_target_value=0.5,
    w_post_exposure_penalty=0.6,
    alpha_complete_continent=1.5,
    beta_break_continent=0.8,
    gamma_mission_target=0.8,
    delta_eliminate_player=1.5,
    min_force_ratio=1.75,
    attack_threshold=1.9,
    max_attacks_per_turn=4,
    optional_card_trade_min_bonus=10,
    fortify_threshold=0.5,
    noise=0.25,
)

BALANCED_PROFILE = AIStrategyProfile(
    name="MEDIO",
    w_bsr=1.5,
    w_frontier=1.2,
    w_continent_progress=1.0,
    w_mission=1.2,
    w_force_ratio=1.2,
    w_target_value=0.9,
    w_post_exposure_penalty=0.4,
    alpha_complete_continent=2.5,
    beta_break_continent=1.8,
    gamma_mission_target=1.8,
    delta_eliminate_player=2.5,
    min_force_ratio=1.25,
    attack_threshold=1.45,
    max_attacks_per_turn=10,
    optional_card_trade_min_bonus=8,
    fortify_threshold=0.25,
    noise=0.05,
)

AGGRESSIVE_PROFILE = AIStrategyProfile(
    name="DIFFICILE",
    w_bsr=1.2,
    w_frontier=1.5,
    w_continent_progress=1.6,
    w_mission=1.8,
    w_force_ratio=1.4,
    w_target_value=1.3,
    w_post_exposure_penalty=0.2,
    alpha_complete_continent=3.5,
    beta_break_continent=2.8,
    gamma_mission_target=2.5,
    delta_eliminate_player=4.0,
    min_force_ratio=1.05,
    attack_threshold=1.15,
    max_attacks_per_turn=18,
    optional_card_trade_min_bonus=4,
    fortify_threshold=0.15,
    noise=0.0,
)

_PROFILE_REGISTRY: dict[str, AIStrategyProfile] = {
    "FACILE": DEFENSIVE_PROFILE,
    "DEFENSIVE": DEFENSIVE_PROFILE,
    "CAUTIOUS": DEFENSIVE_PROFILE,
    "MEDIO": BALANCED_PROFILE,
    "NORMALE": BALANCED_PROFILE,
    "BALANCED": BALANCED_PROFILE,
    "OPPORTUNISTIC": BALANCED_PROFILE,
    "DIFFICILE": AGGRESSIVE_PROFILE,
    "AGGRESSIVO": AGGRESSIVE_PROFILE,
    "AGGRESSIVE": AGGRESSIVE_PROFILE,
}


def get_ai_strategy_profile(difficulty: str | None) -> AIStrategyProfile:
    """Resolve an AIStrategyProfile from bot_difficulty or strategy name."""
    if not difficulty:
        return BALANCED_PROFILE
    return _PROFILE_REGISTRY.get(difficulty.upper(), BALANCED_PROFILE)
