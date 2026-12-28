"""Explicit inventory tool registrations and adapter visibility."""

from .commands import COMMANDS
from .files import FILES
from .queries import QUERIES

REGISTRATIONS = (*QUERIES, *COMMANDS, *FILES)
