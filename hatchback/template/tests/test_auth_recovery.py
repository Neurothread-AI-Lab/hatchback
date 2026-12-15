from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.models.user import User
from app.services.auth import AuthService


@pytest.mark.asyncio
async def test_forgot_password_sends_email(db_session):
    auth_service = AuthService(db_session)
    auth_service.user_service = MagicMock()
    auth_service.user_service.get_user_by_email_and_tenant = AsyncMock()
    auth_service.notification_service = MagicMock()

    user = User(id=uuid4(), email="test@example.com", tenant_id=uuid4())
    auth_service.user_service.get_user_by_email_and_tenant.return_value = user

    await auth_service.forgot_password("test@example.com", user.tenant_id)

    auth_service.notification_service.send_password_recovery_email.assert_called_once()
    args = auth_service.notification_service.send_password_recovery_email.call_args
    assert args[0][0] == "test@example.com"
    assert args[0][1] is not None


@pytest.mark.asyncio
async def test_forgot_password_user_not_found(db_session):
    auth_service = AuthService(db_session)
    auth_service.user_service = MagicMock()
    auth_service.user_service.get_user_by_email_and_tenant = AsyncMock(
        return_value=None
    )
    auth_service.notification_service = MagicMock()

    await auth_service.forgot_password("test@example.com", uuid4())

    auth_service.notification_service.send_password_recovery_email.assert_not_called()


@pytest.mark.asyncio
async def test_reset_password_success(db_session):
    auth_service = AuthService(db_session)
    auth_service.user_service = MagicMock()
    auth_service.user_service.get_user_by_id = AsyncMock()
    auth_service.user_service.update_user = AsyncMock()

    user_id = uuid4()
    token = auth_service.create_password_reset_token(user_id)

    user = User(id=user_id)
    auth_service.user_service.get_user_by_id.return_value = user

    await auth_service.reset_password(token, "newpassword")

    auth_service.user_service.update_user.assert_awaited_once()
    assert auth_service.user_service.update_user.call_args[0][0] == user
    assert auth_service.user_service.update_user.call_args[0][1] == {
        "password": "newpassword"
    }
