"""Bind a test transport to the production inventory handlers."""

from unittest.mock import MagicMock, Mock

from pydantic import SecretStr

from homebox_companion.homebox.auth import HomeboxAccess, HomeboxAuthKind
from homebox_companion.homebox.client import HomeboxGateway
from homebox_companion.inventory.mutations import Mutation


def gateway(client, token="token"):
    if isinstance(client, Mock):
        client.for_group = MagicMock(return_value=client)
        client.base_url = "https://test"
    return HomeboxGateway(client, HomeboxAccess(SecretStr(token), HomeboxAuthKind.LEGACY, "test"))


def mutation(client, token="token"):
    return Mutation(gateway(client, token), MagicMock(), "test")
