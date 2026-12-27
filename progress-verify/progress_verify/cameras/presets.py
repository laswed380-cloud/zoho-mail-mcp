"""Ready-made sets of rules. Hours and limits are starting points to be changed."""

PRESETS = {
    "site": ("Building site", [
        {"type": "seen", "what": "person", "label": "Person on site at night", "hours": "20:00-06:00"},
        {"type": "seen", "what": "vehicle", "label": "Vehicle on site at night", "hours": "20:00-06:00"},
        {"type": "visit", "label": "Watchman round", "hours": "22:00-05:00", "minutes": 120},
        {"type": "cover", "label": "Dust net in place", "thing": "dust net", "mode": "below", "percent": 50, "minutes": 10, "hours": "07:00-19:00"},
        {"type": "idle", "label": "Anti-smog gun or sprinkler running", "hours": "09:00-18:00", "minutes": 30},
        {"type": "ppe", "label": "Helmet and vest on site", "wear": "both", "hours": "07:00-19:00"},
    ]),
    "poultry": ("Poultry shed", [
        {"type": "visit", "label": "Morning feeding round", "hours": "06:00-08:00"},
        {"type": "visit", "label": "Evening feeding round", "hours": "16:00-18:00"},
        # Strict: on real shed footage hens were taken for people at the normal setting.
        {"type": "seen", "what": "person", "label": "Person in the shed at night", "hours": "21:00-05:00", "sureness": "low"},
        {"type": "cover", "label": "Birds piling up here", "thing": "birds", "mode": "above", "percent": 60, "minutes": 10},
        {"type": "cover", "label": "Feed running out", "thing": "feed", "mode": "below", "percent": 20, "minutes": 15, "hours": "06:00-18:00"},
        {"type": "activity", "label": "Birds quieter than usual", "percent": 50, "minutes": 30},
    ]),
    "shop": ("Shop", [
        {"type": "seen", "what": "person", "label": "Person after closing", "hours": "22:00-08:00"},
        {"type": "visit", "label": "Someone at the counter", "hours": "09:00-21:00", "minutes": 30},
    ]),
}
