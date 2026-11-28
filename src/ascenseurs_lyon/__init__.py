"""Historique des pannes d'ascenseurs et d'escaliers mécaniques à Lyon."""

from zoneinfo import ZoneInfo

__version__ = "0.1.0"

#: Fuseau horaire de référence : toutes les dates du flux SYTRAL sont en heure de Lyon.
FUSEAU = ZoneInfo("Europe/Paris")
