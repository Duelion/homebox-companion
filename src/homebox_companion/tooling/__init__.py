"""Explicit inventory tool registrations and adapter visibility."""

from .commands import COMMANDS
from .files import FILES
from .queries import QUERIES
from .records import RECORDS

REGISTRATIONS = (*QUERIES, *COMMANDS, *RECORDS, *FILES)
