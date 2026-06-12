TIER_LIMITS = {
    "student": {
        "queue":                "low",
        "max_tokens_per_hour":  50_000,
        "max_concurrent_jobs":  2,
        "base_priority":        7,
    },
    "researcher": {
        "queue":                "default",
        "max_tokens_per_hour":  200_000,
        "max_concurrent_jobs":  5,
        "base_priority":        4,
    },
    "admin": {
        "queue":                "high",
        "max_tokens_per_hour":  1_000_000,
        "max_concurrent_jobs":  20,
        "base_priority":        1,
    },
}