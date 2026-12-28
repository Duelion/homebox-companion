from unittest.mock import MagicMock

from pydantic import SecretStr

from homebox_companion.chat.session import ChatSession
from homebox_companion.chat.tools import ChatTools
from homebox_companion.homebox.auth import HomeboxAccess, HomeboxAuthKind
from homebox_companion.homebox.client import HomeboxGateway


def chat_tools(client=None):
    gateway = MagicMock(spec=HomeboxGateway)
    gateway.access = MagicMock(identity_scope=None, group_id=None)
    if client is not None:
        client.base_url = "https://test"
        client.for_group.return_value = client
        gateway = HomeboxGateway(client, HomeboxAccess(SecretStr("token"), HomeboxAuthKind.LEGACY, "test", "group"))
    return ChatTools(gateway, ChatSession(), MagicMock())
