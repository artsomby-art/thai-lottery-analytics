"""
models/feature_pattern_model.py — Hybrid Quantitative 3-Layer Engine
โมเดลวิเคราะห์เชิงปริมาณ 3 ชั้น สำหรับเลขท้าย 2 ตัว, เลขหน้า 3 ตัว และเลขท้าย 3 ตัว:
Layer 1: Discrete Hazard Survival Function (โอกาสออกตามรอบระยะห่างที่ไม่ออกรายหลักและรายชุด)
Layer 2: Cross-Prize Lag & Structural Affinity (การไหลของเลขข้ามรางวัล t-1 -> t และโครงสร้างเลขพี่น้อง/คู่เด่น/เลขหาม)
Layer 3: Recency-Weighted 5D Pattern & Dual-Slot Pooling (ผลรวมแต้ม, คู่/คี่, สูง/ต่ำ, ความหลากหลาย, ระยะกระจาย ถ่วงน้ำหนักความใหม่)
"""

from __future__ import annotations

import logging
from typing import Any
import numpy as np

logger = logging.getLogger("models.feature_pattern")

PRIZE_TYPES = ["last_two", "back_three", "front_three"]
PRIZE_LENGTHS = {
    "last_two": 2,
    "back_three": 3,
    "front_three": 3,
}

# Bitcount lookup table for 10-bit integers (0 to 1023)
_POPCOUNT_TABLE = np.array([bin(x).count("1") for x in range(1024)], dtype=np.int8)

SOURCE_LABELS_TH = {
    "back_three": "ไหลจาก 3 ตัวท้าย",
    "front_three": "ไหลจาก 3 ตัวหน้า",
    "last_two": "ไหลจาก 2 ตัวล่าง",
    "first_tail3": "ไหลจากท้ายรางวัลที่ 1",
}


class FeaturePatternModel:
    """
    Hybrid Quantitative 3-Layer Model using Vectorized Joint Likelihood Scoring.
    """

    MODEL_NAME = "feature_pattern"

    def __init__(self) -> None:
        self._profiles: dict[str, dict[str, Any]] = {}
        self._top_predictions: dict[str, list[dict[str, Any]]] = {}
        self._radar_profiles: dict[str, dict[str, Any]] = {}
        self._trained = False

    def train(self, records: list[dict[str, Any]]) -> None:
        """
        Learn empirical 3-layer parameters from historical records (newest first).
        """
        logger.info("Training Hybrid 3-Layer FeaturePatternModel on %d records…", len(records))
        self._top_predictions = {}
        self._radar_profiles = {}

        if not records:
            self._trained = True
            return

        for ptype, length in PRIZE_LENGTHS.items():
            self._profiles[ptype] = self._learn_3layer_profile(records, ptype, length)

        self._trained = True
        logger.info("Hybrid 3-Layer FeaturePatternModel training complete.")

    @staticmethod
    def _extract_nums(record: dict[str, Any], ptype: str, length: int) -> list[str]:
        """Extract normalized digit strings for a prize type (handles dual-slot lists)."""
        val = record.get(ptype)
        if not val:
            return []
        raw_list = val if isinstance(val, list) else [val]
        out: list[str] = []
        for v in raw_list:
            s = str(v).strip().zfill(length)[-length:]
            if s.isdigit():
                out.append(s)
        return out

    def _learn_3layer_profile(
        self, records: list[dict[str, Any]], ptype: str, length: int
    ) -> dict[str, Any]:
        """
        Learn Layer 3 (Recency-Weighted 5D), Layer 1 (Hazard Survival), and Layer 2 (Cross-Prize Lag & Affinity).
        `records` is sorted newest-first (index 0 = most recent draw).
        """
        all_numbers: list[str] = []
        all_weights: list[float] = []

        # Layer 1 tracking: gaps (number of draws since last seen)
        pos_gap = np.full((length, 10), len(records), dtype=np.float64)
        total_space = 10 ** length
        num_gap = np.full(total_space, len(records), dtype=np.float64)

        for draw_idx, r in enumerate(records):
            nums = self._extract_nums(r, ptype, length)
            # Exponential recency weight: recent 12-36 draws get up to 2.5x weight vs 30-yr baseline
            w = 0.4 + 0.6 * float(np.exp(-draw_idx / 36.0))
            for s in nums:
                all_numbers.append(s)
                all_weights.append(w)

                val_int = int(s)
                if num_gap[val_int] > draw_idx:
                    num_gap[val_int] = float(draw_idx)

                for pos, ch in enumerate(s):
                    d = int(ch)
                    if pos_gap[pos, d] > draw_idx:
                        pos_gap[pos, d] = float(draw_idx)

        if not all_numbers:
            return self._default_profile(length)

        digits = np.array([[int(c) for c in num] for num in all_numbers], dtype=np.int8)
        weights = np.array(all_weights, dtype=np.float64)
        w_sum = float(weights.sum()) or 1.0

        # --- Layer 3: Recency-Weighted 5D Feature Distributions ---
        d_sums = digits.sum(axis=1).astype(np.float64)
        mu_sum = float(np.sum(d_sums * weights) / w_sum)
        var_sum = float(np.sum(((d_sums - mu_sum) ** 2) * weights) / w_sum)
        sigma_sum = float(np.sqrt(var_sum)) if var_sum > 0.25 else 1.0

        evens = (digits % 2 == 0).sum(axis=1)
        p_even = np.zeros(length + 1, dtype=np.float64)
        for k in range(length + 1):
            p_even[k] = float(weights[evens == k].sum()) + 1.0
        p_even /= p_even.sum()

        highs = (digits >= 5).sum(axis=1)
        p_high = np.zeros(length + 1, dtype=np.float64)
        for k in range(length + 1):
            p_high[k] = float(weights[highs == k].sum()) + 1.0
        p_high /= p_high.sum()

        p_unique = np.zeros(length + 1, dtype=np.float64)
        for idx_row, row in enumerate(digits):
            u = len(set(row.tolist()))
            p_unique[u] += weights[idx_row]
        p_unique += 0.5
        p_unique /= p_unique.sum()

        spans = digits.max(axis=1) - digits.min(axis=1)
        p_span = np.zeros(10, dtype=np.float64)
        for s in range(10):
            p_span[s] = float(weights[spans == s].sum()) + 1.0
        p_span /= p_span.sum()

        pos_freq = np.zeros((length, 10), dtype=np.float64)
        for pos in range(length):
            for d in range(10):
                pos_freq[pos, d] = float(weights[digits[:, pos] == d].sum()) + 1.0
            pos_freq[pos] /= pos_freq[pos].sum()

        # --- Layer 1: Discrete Hazard Survival Multiplier ---
        # For 2-digit (1 slot/draw), mean positional digit recurrence ~ 10 draws.
        # For 3-digit (2 slots/draw), mean positional digit recurrence ~ 5.26 draws.
        slots_per_draw = 2.0 if ptype in ("front_three", "back_three") else 1.0
        mu_pos = 10.0 / slots_per_draw
        mu_num = float(total_space) / slots_per_draw

        # Smooth bounded survival hazard multiplier [0.74, 1.35]
        h_pos = 1.0 + 0.35 * np.tanh((pos_gap - mu_pos) / mu_pos)
        h_num = 1.0 + 0.25 * np.tanh((num_gap - mu_num) / mu_num)

        # --- Layer 2A: Cross-Prize Lag Flow (t-1 -> t) ---
        source_lifts = self._learn_cross_prize_lags(records, ptype, length)
        latest_sources = self._extract_latest_sources(records[0])

        # --- Layer 2B: Structural Affinity (Sibling & Mirror Regime) ---
        recent_n = min(len(digits), 36)
        recent_digits = digits[:recent_n]
        sibling_rate = 0.0
        mirror_rate = 0.0
        for row in recent_digits:
            diffs = [abs(int(row[i]) - int(row[j])) for i in range(length) for j in range(i + 1, length)]
            if 1 in diffs or 9 in diffs:
                sibling_rate += 1.0
            if 5 in diffs:
                mirror_rate += 1.0
        sibling_rate = (sibling_rate + 2.0) / (recent_n + 4.0)
        mirror_rate = (mirror_rate + 2.0) / (recent_n + 4.0)

        return {
            "mu_sum": mu_sum,
            "sigma_sum": sigma_sum,
            "p_even": p_even,
            "p_high": p_high,
            "p_unique": p_unique,
            "p_span": p_span,
            "pos_freq": pos_freq,
            "pos_gap": pos_gap,
            "num_gap": num_gap,
            "h_pos": h_pos,
            "h_num": h_num,
            "source_lifts": source_lifts,
            "latest_sources": latest_sources,
            "sibling_rate": sibling_rate,
            "mirror_rate": mirror_rate,
        }

    def _default_profile(self, length: int) -> dict[str, Any]:
        total_space = 10 ** length
        return {
            "mu_sum": length * 4.5,
            "sigma_sum": float(np.sqrt(length * 8.25)),
            "p_even": np.ones(length + 1) / (length + 1),
            "p_high": np.ones(length + 1) / (length + 1),
            "p_unique": np.ones(length + 1) / (length + 1),
            "p_span": np.ones(10) / 10.0,
            "pos_freq": np.ones((length, 10)) / 10.0,
            "pos_gap": np.zeros((length, 10)),
            "num_gap": np.zeros(total_space),
            "h_pos": np.ones((length, 10)),
            "h_num": np.ones(total_space),
            "source_lifts": {"back_three": 1.0, "front_three": 1.0, "last_two": 1.0, "first_tail3": 1.0},
            "latest_sources": {},
            "sibling_rate": 0.35,
            "mirror_rate": 0.25,
        }

    def _extract_latest_sources(self, rec: dict[str, Any]) -> dict[str, set[int]]:
        """Extract digit sets from each prize category of a draw record."""
        sources: dict[str, set[int]] = {
            "back_three": set(),
            "front_three": set(),
            "last_two": set(),
            "first_tail3": set(),
        }
        for s in self._extract_nums(rec, "back_three", 3):
            sources["back_three"].update(int(c) for c in s)
        for s in self._extract_nums(rec, "front_three", 3):
            sources["front_three"].update(int(c) for c in s)
        for s in self._extract_nums(rec, "last_two", 2):
            sources["last_two"].update(int(c) for c in s)
        fp = str(rec.get("first_prize") or rec.get("first") or "").strip()
        if len(fp) >= 3 and fp[-3:].isdigit():
            sources["first_tail3"].update(int(c) for c in fp[-3:])
        return sources

    def _learn_cross_prize_lags(
        self, records: list[dict[str, Any]], target_ptype: str, length: int
    ) -> dict[str, float]:
        """
        Measure empirical digit transfer lift from draw t-1 sources into draw t target prize.
        """
        if len(records) < 10:
            return {"back_three": 1.05, "front_three": 1.05, "last_two": 1.05, "first_tail3": 1.05}

        window = min(len(records) - 1, 180)
        hits = {k: 0.0 for k in ("back_three", "front_three", "last_two", "first_tail3")}
        expected = {k: 0.0 for k in ("back_three", "front_three", "last_two", "first_tail3")}

        for i in range(window):
            curr_nums = self._extract_nums(records[i], target_ptype, length)
            prev_sources = self._extract_latest_sources(records[i + 1])
            if not curr_nums:
                continue
            curr_digits = {int(c) for num in curr_nums for c in num}
            for src_name, src_digits in prev_sources.items():
                if not src_digits:
                    continue
                overlap = len(curr_digits & src_digits)
                hits[src_name] += overlap
                # Expected random overlap under uniform digits
                expected[src_name] += (len(curr_digits) * len(src_digits)) / 10.0

        lifts: dict[str, float] = {}
        for k in hits:
            ratio = (hits[k] + 5.0) / (expected[k] + 5.0)
            lifts[k] = float(np.clip(ratio, 0.90, 1.25))
        return lifts

    def get_positional_probs(self, prize_type: str) -> dict[int, dict[str, float]]:
        """
        Return hazard-adjusted positional probability distributions for Ensemble stacking.
        """
        length = PRIZE_LENGTHS.get(prize_type, 2)
        profile = self._profiles.get(prize_type)
        if not profile:
            profile = self._default_profile(length)

        pos_freq = profile["pos_freq"]
        h_pos = profile["h_pos"]
        combined = pos_freq * h_pos

        out: dict[int, dict[str, float]] = {}
        for pos in range(length):
            row = combined[pos]
            tot = float(row.sum()) or 1.0
            out[pos] = {str(d): float(row[d] / tot) for d in range(10)}
        return out

    def predict_prize(self, prize_type: str, top_n: int = 10) -> list[dict[str, Any]]:
        """
        Generate top predictions for 2-digit or 3-digit prizes using Hybrid 3-Layer Scoring.
        """
        length = PRIZE_LENGTHS.get(prize_type, 2)
        profile = self._profiles.get(prize_type)
        if not profile:
            profile = self._default_profile(length)

        mu_sum = profile["mu_sum"]
        sigma_sum = profile["sigma_sum"]
        p_even = profile["p_even"]
        p_high = profile["p_high"]
        p_unique = profile["p_unique"]
        p_span = profile["p_span"]
        pos_freq = profile["pos_freq"]
        h_pos = profile["h_pos"]
        h_num = profile["h_num"]
        num_gap = profile["num_gap"]
        source_lifts = profile["source_lifts"]
        latest_sources = profile["latest_sources"]
        sibling_rate = profile["sibling_rate"]
        mirror_rate = profile["mirror_rate"]

        if length == 2:
            nums = np.arange(100, dtype=np.int16)
            d0 = nums // 10
            d1 = nums % 10
            digit_cols = [d0, d1]
            d_sum = d0 + d1
            even_cnt = (d0 % 2 == 0).astype(np.int8) + (d1 % 2 == 0)
            high_cnt = (d0 >= 5).astype(np.int8) + (d1 >= 5)
            span = np.abs(d0 - d1)
            uniq = np.where(d0 == d1, 1, 2)
            l_pos = (pos_freq[0, d0] * h_pos[0, d0]) * (pos_freq[1, d1] * h_pos[1, d1])
            has_sibling = (span == 1) | (span == 9)
            has_mirror = span == 5
        else:
            nums = np.arange(1000, dtype=np.int16)
            d0 = nums // 100
            d1 = (nums // 10) % 10
            d2 = nums % 10
            digit_cols = [d0, d1, d2]
            d_sum = d0 + d1 + d2
            even_cnt = (d0 % 2 == 0).astype(np.int8) + (d1 % 2 == 0) + (d2 % 2 == 0)
            high_cnt = (d0 >= 5).astype(np.int8) + (d1 >= 5) + (d2 >= 5)
            max_d = np.maximum.reduce([d0, d1, d2])
            min_d = np.minimum.reduce([d0, d1, d2])
            span = max_d - min_d
            mask = (1 << d0) | (1 << d1) | (1 << d2)
            uniq = _POPCOUNT_TABLE[mask]
            l_pos = (
                (pos_freq[0, d0] * h_pos[0, d0])
                * (pos_freq[1, d1] * h_pos[1, d1])
                * (pos_freq[2, d2] * h_pos[2, d2])
            )
            diff01 = np.abs(d0 - d1)
            diff12 = np.abs(d1 - d2)
            diff02 = np.abs(d0 - d2)
            has_sibling = (diff01 == 1) | (diff12 == 1) | (diff02 == 1) | (diff01 == 9) | (diff12 == 9) | (diff02 == 9)
            has_mirror = (diff01 == 5) | (diff12 == 5) | (diff02 == 5)

        # Layer 3: 5D Feature Likelihood
        l_sum = np.exp(-0.5 * ((d_sum - mu_sum) / sigma_sum) ** 2)
        l_even = p_even[even_cnt]
        l_high = p_high[high_cnt]
        l_span = p_span[span]
        l_uniq = p_unique[uniq]
        l_5d = l_sum * l_even * l_high * l_span * l_uniq

        # Layer 2A: Cross-Prize Flow Score & Dominant Signal per Candidate
        flow_mult = np.ones(len(nums), dtype=np.float64)
        best_flow_source = [""] * len(nums)
        best_flow_contrib = np.zeros(len(nums), dtype=np.float64)

        for src_name, src_digits in latest_sources.items():
            if not src_digits:
                continue
            lift = source_lifts.get(src_name, 1.0)
            hit_mask = np.zeros(len(nums), dtype=np.int8)
            for col in digit_cols:
                hit_mask += np.isin(col, list(src_digits)).astype(np.int8)
            # Smooth boost per overlapping digit scaled by empirical cross-prize transfer lift
            contrib = np.where(hit_mask > 0, (lift - 0.85) * np.minimum(hit_mask, 2) * 0.12, 0.0)
            flow_mult += contrib
            for idx in np.where(contrib > best_flow_contrib)[0]:
                best_flow_contrib[idx] = contrib[idx]
                best_flow_source[idx] = SOURCE_LABELS_TH.get(src_name, "")

        # Layer 2B: Structural Affinity
        struct_mult = np.ones(len(nums), dtype=np.float64)
        struct_mult += np.where(has_sibling, 0.10 * sibling_rate, 0.0)
        struct_mult += np.where(has_mirror, 0.10 * mirror_rate, 0.0)

        # Combined Hybrid 3-Layer Joint Score
        joint_scores = l_5d * (l_pos ** 0.6) * h_num * flow_mult * struct_mult

        top_indices = np.argsort(joint_scores)[::-1][:top_n]
        max_score = float(joint_scores[top_indices[0]]) if len(top_indices) > 0 and joint_scores[top_indices[0]] > 0 else 1.0

        results: list[dict[str, Any]] = []
        fmt = f"0{length}d"
        for idx in top_indices:
            num_str = format(int(idx), fmt)
            raw_score = float(joint_scores[idx])
            score = round(raw_score / max_score, 4)
            gap_d = int(num_gap[idx])
            haz_val = round(float(h_num[idx]), 2)
            flow_sig = best_flow_source[idx]
            if not flow_sig:
                flow_sig = "ครบรอบ Gap Hazard" if haz_val >= 1.05 else "โครงสร้าง 5D สมดุล"

            breakdown = {
                "digit_sum": int(d_sum[idx]),
                "even_odd": f"{int(even_cnt[idx])}:{length - int(even_cnt[idx])}",
                "high_low": f"{int(high_cnt[idx])}:{length - int(high_cnt[idx])}",
                "unique_digits": int(uniq[idx]),
                "span": int(span[idx]),
                "gap_draws": gap_d,
                "hazard_score": haz_val,
                "flow_signal": flow_sig,
                "pattern_label": f"แต้ม {int(d_sum[idx])} | คู่:คี่ {int(even_cnt[idx])}:{length - int(even_cnt[idx])} | {flow_sig}",
            }
            results.append({"number": num_str, "score": score, "feature_breakdown": breakdown})

        self._top_predictions[prize_type] = results
        self._radar_profiles[prize_type] = self._build_radar_profile(
            results, profile, length, float(flow_mult[top_indices[0]]) if len(top_indices) > 0 else 1.0,
            float(struct_mult[top_indices[0]]) if len(top_indices) > 0 else 1.0,
        )
        return results

    def _build_radar_profile(
        self,
        top_results: list[dict[str, Any]],
        profile: dict[str, Any],
        length: int,
        top_flow: float = 1.0,
        top_struct: float = 1.0,
    ) -> dict[str, Any]:
        """
        Build a normalized 5-dimension radar profile for the Hybrid 3-Layer Engine.
        """
        dimensions = [
            {"name": "ผลรวมแต้ม (Sum)", "max": 100},
            {"name": "สมดุลคู่/คี่-สูง/ต่ำ", "max": 100},
            {"name": "รอบระยะห่าง (Hazard)", "max": 100},
            {"name": "ไหลข้ามรางวัล (Flow)", "max": 100},
            {"name": "ระยะกระจาย (Span)", "max": 100},
        ]
        if not top_results:
            return {
                "dimensions": dimensions,
                "ideal": [100, 100, 100, 100, 100],
                "top_predicted": [90, 90, 90, 90, 90],
                "top_number": "--",
            }

        top1 = top_results[0]
        fb = top1.get("feature_breakdown", {})
        d_sum = fb.get("digit_sum", length * 4.5)
        mu_sum = profile["mu_sum"]
        sigma_sum = profile["sigma_sum"]

        sum_score = max(25, min(100, int(100 - (abs(d_sum - mu_sum) / (2.0 * sigma_sum)) * 45)))

        even_parts = [int(x) for x in fb.get("even_odd", "1:1").split(":")]
        ev_cnt = even_parts[0] if even_parts else length // 2
        p_ev = profile["p_even"][ev_cnt] if ev_cnt < len(profile["p_even"]) else 0.5
        even_score = (p_ev / profile["p_even"].max()) * 100

        hl_parts = [int(x) for x in fb.get("high_low", "1:1").split(":")]
        hi_cnt = hl_parts[0] if hl_parts else length // 2
        p_hi = profile["p_high"][hi_cnt] if hi_cnt < len(profile["p_high"]) else 0.5
        high_score = (p_hi / profile["p_high"].max()) * 100
        parity_score = max(35, min(100, int((even_score + high_score) / 2.0)))

        haz_val = fb.get("hazard_score", 1.0)
        hazard_score = max(40, min(100, int(70 + (haz_val - 1.0) * 120)))

        flow_score = max(45, min(100, int(65 + (top_flow - 1.0) * 140)))

        sp_cnt = fb.get("span", 4)
        p_sp = profile["p_span"][sp_cnt] if sp_cnt < len(profile["p_span"]) else 0.5
        span_score = max(35, min(100, int(((p_sp / profile["p_span"].max()) * 85) + (top_struct - 1.0) * 150)))

        return {
            "dimensions": dimensions,
            "ideal": [100, 100, 100, 100, 100],
            "top_predicted": [sum_score, parity_score, hazard_score, flow_score, span_score],
            "top_number": top1.get("number", "--"),
        }

    def predict_for_backtest(self, prize_type: str) -> list[str]:
        """Standalone prediction for backtesting, returning top 10 predicted numbers."""
        if prize_type not in PRIZE_LENGTHS:
            return []
        preds = self.predict_prize(prize_type, top_n=10)
        return [p["number"] for p in preds]

    def get_radar_profile(self, prize_type: str) -> dict[str, Any]:
        """Get radar profile for the specified prize type."""
        return self._radar_profiles.get(prize_type, {})
