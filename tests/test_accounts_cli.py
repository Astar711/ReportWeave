from secrets import token_urlsafe
from unittest.mock import MagicMock, patch
from uuid import uuid4

from typer.testing import CliRunner

from reportweave.interfaces.cli import app


def test_accounts_cli():
    """真实命令解析和隐藏输入，替换数据库边界。"""
    secret = token_urlsafe()
    service = MagicMock()
    key = uuid4()
    service.create_user.return_value.id = key
    with patch("reportweave.interfaces.accounts._service") as factory:
        factory.return_value.__enter__.return_value = service
        for args in (["create", "employee", "员工"], ["reset-password", str(key)],
                     ["disable", str(key)], ["enable", str(key)]):
            result = CliRunner().invoke(app, ["accounts", *args], input=f"{secret}\n{secret}\n")
            assert result.exit_code == 0, result.output
            assert secret not in result.output and "$argon2" not in result.output
    service.create_user.assert_called_once_with("employee", "员工", secret)
    service.reset_password.assert_called_once_with(key, secret)
    service.disable_user.assert_called_once_with(key)
    service.enable_user.assert_called_once_with(key)
