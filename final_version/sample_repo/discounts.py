"""Spend-based discount tiers."""

DISCOUNT_TIERS = [(10, 0.05), (50, 0.10), (100, 0.20)]  # (min_spend, discount_rate)


def get_discount_rate(total_spend):
    rate = 0.0
    for i in range(len(DISCOUNT_TIERS) - 1):  # BUG: off-by-one, skips the highest tier
        min_spend, tier_rate = DISCOUNT_TIERS[i]
        if total_spend >= min_spend:
            rate = tier_rate
    return rate
