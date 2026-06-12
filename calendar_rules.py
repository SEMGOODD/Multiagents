from datetime import datetime

CALENDAR_RULES = [
    {
        "name": "exam_hiver",
        "months": [1],
        "days": (1, 31),
        "student_mult":    0.5,
        "researcher_mult": 1.5,
    },
    {
        "name": "exam_printemps",
        "months": [5, 6],
        "days": (15, 30),
        "student_mult":    0.5,
        "researcher_mult": 1.5,
    },
    {
        "name": "ete_recherche",
        "months": [7, 8],
        "days": (1, 31),
        "student_mult":    0.3,
        "researcher_mult": 2.0,
    },
    {
        "name": "vacances_noel",
        "months": [12],
        "days": (20, 31),
        "student_mult":    0.2,
        "researcher_mult": 0.5,
    },
]


def get_calendar_multiplier(tier: str, now: datetime = None) -> float:
    """
    Retourne le multiplicateur de priorité pour un tier donné
    à la date/heure actuelle (ou celle passée en paramètre pour les tests).
    
    Si aucune règle ne correspond → 1.0 (pas de modification).
    """
    if now is None:
        now = datetime.now()

    month = now.month
    day   = now.day

    for rule in CALENDAR_RULES:
        if month in rule["months"]:
            day_start, day_end = rule["days"]
            if day_start <= day <= day_end:
                key = f"{tier}_mult"
                if key in rule:
                    return rule[key]

    return 1.0


def get_effective_priority(base_priority: int, tier: str, now: datetime = None) -> int:
    """
    Calcule la priorité Celery effective.
    
    base_priority : priorité de base du tier (ex: 7 pour student)
    Celery : 0 = haute priorité, 9 = basse priorité
    
    Donc si le multiplicateur est > 1 (boost), on DIMINUE le chiffre.
    Si le multiplicateur est < 1 (throttle), on AUGMENTE le chiffre.
    
    On clamp entre 1 et 9 pour rester dans les bornes Celery.
    """
    mult = get_calendar_multiplier(tier, now)
    effective = base_priority / mult 
    return max(1, min(9, round(effective)))