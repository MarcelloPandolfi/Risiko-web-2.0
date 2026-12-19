from __future__ import annotations

import random
from typing import TYPE_CHECKING

from GameCore.domain.rule_engine import MoveCommand, MoveResult, RuleEngine
from GameCore.domain.strategies import AIStrategyProfile, get_ai_strategy_profile

if TYPE_CHECKING:
    from GameCore.domain.rule_engine import GamePlayer, GameSession, TerritoryState


class AIBotHeuristic:
    """Utility-based heuristic AI agent for Risk Web 2.0."""

    def __init__(
        self,
        difficulty: str | None = "MEDIO",
        profile: AIStrategyProfile | None = None,
        engine: RuleEngine | None = None,
        rng: random.Random | None = None,
    ):
        self.profile = profile or get_ai_strategy_profile(difficulty)
        self.engine = engine or RuleEngine()
        self.rng = rng or random.Random()
        self._attacks_this_turn = 0

    def reset_turn_counters(self) -> None:
        self._attacks_this_turn = 0

    # ------------------------------------------------------------------
    # Board & strategic metrics (ref. docs/02 section 4.2)
    # ------------------------------------------------------------------

    def enemy_neighbors(
        self,
        session: GameSession,
        territory_state: TerritoryState,
        player: GamePlayer,
    ) -> list[TerritoryState]:
        neighbors = []
        for adj_code in territory_state.territory.adjacencies:
            adj_state = session.board.get_territory_state(adj_code)
            if adj_state.owner is not None and adj_state.owner.id != player.id:
                neighbors.append(adj_state)
        return neighbors

    def enemy_exposure(
        self,
        session: GameSession,
        territory_state: TerritoryState,
        player: GamePlayer,
    ) -> int:
        return sum(n.armate_presenti for n in self.enemy_neighbors(session, territory_state, player))

    def border_security_ratio(
        self,
        session: GameSession,
        territory_state: TerritoryState,
        player: GamePlayer,
    ) -> float:
        exposure = self.enemy_exposure(session, territory_state, player)
        if exposure == 0:
            return 0.0
        return exposure / max(1, territory_state.armate_presenti)

    def _continent_for_territory(self, session: GameSession, territory_code: str):
        for continent in session.board.continents.values():
            if territory_code in continent.territory_codes:
                return continent
        return None

    def continent_progress(
        self,
        session: GameSession,
        player: GamePlayer,
        continent_name: str,
    ) -> float:
        continent = session.board.continents.get(continent_name)
        if continent is None or not continent.territory_codes:
            return 0.0
        owned = sum(
            1
            for code in continent.territory_codes
            if session.board.get_territory_state(code).owner is not None
            and session.board.get_territory_state(code).owner.id == player.id
        )
        return owned / len(continent.territory_codes)

    def is_mission_target(
        self,
        session: GameSession,
        player: GamePlayer,
        territory_code: str,
    ) -> float:
        mission = player.secret_mission
        if mission is None:
            return 0.0
        params = mission.parametri_json or {}
        tipo = mission.tipo_obiettivo

        if tipo == "CONQUISTA_CONTINENTI":
            target_conts = set(params.get("continents", []))
            cont = self._continent_for_territory(session, territory_code)
            if cont is not None and cont.name in target_conts:
                return 1.0
            return 0.0

        if tipo == "DISTRUGGI_ARMATA":
            target_color = params.get("target_color")
            ts = session.board.get_territory_state(territory_code)
            if ts.owner is not None and ts.owner.color_armata == target_color:
                return 1.0
            for adj_code in ts.territory.adjacencies:
                adj = session.board.get_territory_state(adj_code)
                if adj.owner is not None and adj.owner.color_armata == target_color:
                    return 0.5
            return 0.0

        if tipo == "CONQUISTA_TERRITORI":
            min_troops = int(params.get("min_troops_per_territory", 1))
            ts = session.board.get_territory_state(territory_code)
            if ts.owner == player and ts.armate_presenti < min_troops:
                return 1.0
            return 0.5

        return 0.0

    def would_complete_continent(
        self,
        session: GameSession,
        player: GamePlayer,
        target_code: str,
    ) -> float:
        cont = self._continent_for_territory(session, target_code)
        if cont is None:
            return 0.0
        missing = [
            code
            for code in cont.territory_codes
            if session.board.get_territory_state(code).owner is None
            or session.board.get_territory_state(code).owner.id != player.id
        ]
        if missing == [target_code]:
            return float(cont.bonus_armate)
        return 0.0

    def would_break_enemy_continent(
        self,
        session: GameSession,
        target_state: TerritoryState,
    ) -> float:
        if target_state.owner is None:
            return 0.0
        cont = self._continent_for_territory(session, target_state.territory.code)
        if cont is None:
            return 0.0
        if session.board.controls_continent(target_state.owner.id, cont.name):
            return 1.0
        return 0.0

    def would_eliminate_player(
        self,
        session: GameSession,
        target_state: TerritoryState,
    ) -> float:
        if target_state.owner is None:
            return 0.0
        enemy_territories = session.board.get_player_territories(target_state.owner.id)
        return 1.0 if len(enemy_territories) == 1 else 0.0

    def _apply_noise(self, score: float) -> float:
        if self.profile.noise <= 0.0:
            return score
        return score + self.rng.uniform(-self.profile.noise, self.profile.noise)

    # ------------------------------------------------------------------
    # Phase decision methods
    # ------------------------------------------------------------------

    def _reinforce_utility(
        self,
        session: GameSession,
        player: GamePlayer,
        ts: TerritoryState,
    ) -> float:
        bsr = self.border_security_ratio(session, ts, player)
        is_frontier = 1.0 if bsr > 0.0 else 0.0
        cont = self._continent_for_territory(session, ts.territory.code)
        cont_score = 0.0
        if cont is not None:
            prog = self.continent_progress(session, player, cont.name)
            # Favor continents close to completion (not yet 100%)
            if 0.0 < prog < 1.0:
                cont_score = prog * cont.bonus_armate
        mission_score = self.is_mission_target(session, player, ts.territory.code)

        score = (
            self.profile.w_bsr * bsr
            + self.profile.w_frontier * is_frontier
            + self.profile.w_continent_progress * cont_score
            + self.profile.w_mission * mission_score
        )
        return self._apply_noise(score)

    def choose_setup_deploy(self, session: GameSession, player: GamePlayer) -> MoveCommand:
        owned = session.board.get_player_territories(player.id)
        if not owned or player.available_troops <= 0:
            return MoveCommand("end_phase", sender_type="AI_BOT")

        frontiers = [ts for ts in owned if self.enemy_neighbors(session, ts, player)]
        candidates = frontiers or owned
        best = max(candidates, key=lambda ts: self._reinforce_utility(session, player, ts))
        qty = min(3, player.available_troops)
        return MoveCommand(
            "deploy_troops",
            {"territory_code": best.territory.code, "count": qty},
            sender_type="AI_BOT",
        )

    def choose_deploy(self, session: GameSession, player: GamePlayer) -> MoveCommand:
        # 1. Check card set trading
        valid_sets = self.engine.get_valid_card_sets(player)
        if valid_sets:
            best_set = max(valid_sets, key=lambda cards: self.engine.calculate_card_bonus(cards))
            best_bonus = self.engine.calculate_card_bonus(best_set)
            if (
                self.engine.must_trade_cards(player)
                or best_bonus >= self.profile.optional_card_trade_min_bonus
            ):
                return MoveCommand(
                    "play_cards",
                    {"card_ids": [c.id for c in best_set]},
                    sender_type="AI_BOT",
                )

        # 2. Deploy remaining troops
        if player.available_troops > 0:
            owned = session.board.get_player_territories(player.id)
            if not owned:
                return MoveCommand("end_phase", sender_type="AI_BOT")

            frontiers = [ts for ts in owned if self.enemy_neighbors(session, ts, player)]
            candidates = frontiers or owned
            best = max(candidates, key=lambda ts: self._reinforce_utility(session, player, ts))
            # Deploy 1 troop per decision step so reinforcements spread intelligently across fronts
            return MoveCommand(
                "deploy_troops",
                {"territory_code": best.territory.code, "count": 1},
                sender_type="AI_BOT",
            )

        # 3. Done reinforcing
        return MoveCommand("end_phase", sender_type="AI_BOT")

    def _attack_utility(
        self,
        session: GameSession,
        player: GamePlayer,
        src: TerritoryState,
        dst: TerritoryState,
    ) -> tuple[float, float]:
        force_ratio = (src.armate_presenti - 1) / max(1, dst.armate_presenti)

        complete_bonus = self.would_complete_continent(session, player, dst.territory.code)
        break_enemy = self.would_break_enemy_continent(session, dst)
        mission_val = self.is_mission_target(session, player, dst.territory.code)
        elim_val = self.would_eliminate_player(session, dst)

        target_value = (
            self.profile.alpha_complete_continent * complete_bonus
            + self.profile.beta_break_continent * break_enemy
            + self.profile.gamma_mission_target * mission_val
            + self.profile.delta_eliminate_player * elim_val
        )

        # Estimate post-attack exposure on source territory
        other_enemy_troops = sum(
            n.armate_presenti
            for n in self.enemy_neighbors(session, src, player)
            if n.territory.code != dst.territory.code
        )
        post_bsr = other_enemy_troops / max(1, src.armate_presenti - 1)

        utility = (
            self.profile.w_force_ratio * force_ratio
            + self.profile.w_target_value * target_value
            - self.profile.w_post_exposure_penalty * post_bsr
        )
        return force_ratio, self._apply_noise(utility)

    def choose_attack(self, session: GameSession, player: GamePlayer) -> MoveCommand:
        if self._attacks_this_turn >= self.profile.max_attacks_per_turn:
            return MoveCommand("end_phase", sender_type="AI_BOT")

        legal_attacks = self.engine.get_legal_attacks(session, player)
        if not legal_attacks:
            return MoveCommand("end_phase", sender_type="AI_BOT")

        best_move = None
        best_utility = float("-inf")

        for src, dst, max_dice in legal_attacks:
            force_ratio, utility = self._attack_utility(session, player, src, dst)
            if force_ratio < self.profile.min_force_ratio:
                continue
            if utility > best_utility:
                best_utility = utility
                best_move = (src, dst, max_dice)

        if best_move is None or best_utility < self.profile.attack_threshold:
            return MoveCommand("end_phase", sender_type="AI_BOT")

        src, dst, max_dice = best_move
        other_enemies = [
            n for n in self.enemy_neighbors(session, src, player)
            if n.territory.code != dst.territory.code
        ]
        if not other_enemies:
            move_troops = src.armate_presenti - 1
        else:
            keep = max(
                1,
                min(
                    src.armate_presenti - 1,
                    round(sum(n.armate_presenti for n in other_enemies) * 0.6),
                ),
            )
            move_troops = min(
                src.armate_presenti - 1,
                max(max_dice, src.armate_presenti - keep),
            )

        self._attacks_this_turn += 1
        return MoveCommand(
            "attack",
            {
                "from_territory": src.territory.code,
                "to_territory": dst.territory.code,
                "dice_count": max_dice,
                "move_troops": move_troops,
            },
            sender_type="AI_BOT",
        )

    def choose_fortify(self, session: GameSession, player: GamePlayer) -> MoveCommand:
        legal_fortifies = self.engine.get_legal_fortifies(session, player)
        if not legal_fortifies:
            return MoveCommand("end_phase", sender_type="AI_BOT")

        best_move = None
        best_utility = float("-inf")

        for src, dst, max_movable in legal_fortifies:
            bsr_src = self.border_security_ratio(session, src, player)
            bsr_dst = self.border_security_ratio(session, dst, player)
            if bsr_dst <= bsr_src:
                continue
            utility = (bsr_dst - bsr_src) * max_movable
            if utility > best_utility:
                best_utility = utility
                best_move = (src, dst, max_movable, bsr_src)

        if best_move is None or best_utility <= self.profile.fortify_threshold:
            return MoveCommand("end_phase", sender_type="AI_BOT")

        src, dst, max_movable, bsr_src = best_move
        # Drain interior territories completely; leave half cover if source is also on border
        if bsr_src == 0.0:
            qty = max_movable
        else:
            qty = max(1, max_movable // 2)

        return MoveCommand(
            "fortify",
            {
                "from_territory": src.territory.code,
                "to_territory": dst.territory.code,
                "count": qty,
            },
            sender_type="AI_BOT",
        )

    # ------------------------------------------------------------------
    # Full turn driver with infinite-loop protection
    # ------------------------------------------------------------------

    def play_full_turn(
        self,
        session: GameSession,
        engine: RuleEngine,
        player: GamePlayer,
        max_steps: int = 120,
    ) -> list[MoveResult]:
        """Execute a complete AI turn (or single SETUP step) safely without infinite loops."""
        results: list[MoveResult] = []
        self.reset_turn_counters()

        if session.status not in ("SETUP", "IN_CORSO"):
            return results
        if session.active_player.id != player.id:
            return results

        if session.status == "SETUP":
            cmd = self.choose_setup_deploy(session, player)
            res = session.execute_action(player.id, cmd, engine)
            results.append(res)
            return results

        for _ in range(max_steps):
            if session.status != "IN_CORSO" or session.active_player.id != player.id:
                break

            cmd = player.take_turn(session)
            res = session.execute_action(player.id, cmd, engine)
            results.append(res)

            if not res.success:
                # Safety fallback: force end_phase so bot can never stall
                fallback = session.execute_action(
                    player.id,
                    MoveCommand("end_phase", sender_type="AI_BOT"),
                    engine,
                )
                results.append(fallback)
                if not fallback.success:
                    break

        # Final safety guard: if still bot's turn after max_steps, advance phases cleanly
        guard = 0
        while (
            session.status == "IN_CORSO"
            and session.active_player.id == player.id
            and guard < 4
        ):
            guard += 1
            if player.available_troops > 0 and session.current_phase.get_phase_name() == "RINFORZO":
                owned = session.board.get_player_territories(player.id)
                if owned:
                    dump_cmd = MoveCommand(
                        "deploy_troops",
                        {"territory_code": owned[0].territory.code, "count": player.available_troops},
                        sender_type="AI_BOT",
                    )
                    results.append(session.execute_action(player.id, dump_cmd, engine))
            res = session.execute_action(
                player.id,
                MoveCommand("end_phase", sender_type="AI_BOT"),
                engine,
            )
            results.append(res)
            if not res.success:
                break

        return results
