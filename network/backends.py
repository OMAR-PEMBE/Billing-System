"""Stable router-control API used by billing, regardless of router vendor."""

import secrets
import uuid

from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone

from .models import Router, RouterAccessAccount, RouterCommandLog, RouterSession
from .routeros import RouterConnectionError, get_router_identity


class SimulatedRouterBackend:
    def __init__(self, router):
        self.router = router

    def identity(self):
        return f"Simulator: {self.router.name}"

    def provision_account(self, *, username, download_speed_mbps, upload_speed_mbps, expires_at=None):
        account, _ = RouterAccessAccount.objects.update_or_create(
            router=self.router,
            username=username,
            defaults={
                "download_speed_mbps": download_speed_mbps,
                "upload_speed_mbps": upload_speed_mbps,
                "expires_at": expires_at,
                "is_active": True,
                "external_id": f"sim-{self.router_id}-{username}",
            },
        )
        if not account.password_hash:
            account.generated_access_code = self.reset_access_code(account)
        self._log("provision", username, "Simulated access account is active.")
        return account

    @property
    def router_id(self):
        return self.router.pk

    def suspend_account(self, username):
        account = self.router.access_accounts.filter(username=username).first()
        updated = bool(account)
        if account:
            account.is_active = False
            account.save(update_fields=["is_active", "updated_at"])
            for session in account.sessions.filter(is_active=True):
                self.disconnect(session, "Account suspended")
        self._log("suspend", username, "Account suspended." if updated else "Account not found.", bool(updated))
        return bool(updated)

    def active_accounts(self):
        now = timezone.now()
        return self.router.access_accounts.filter(is_active=True).exclude(expires_at__lte=now)

    def reset_access_code(self, account):
        code = secrets.token_hex(4).upper()
        account.password_hash = make_password(code)
        account.credential_created_at = timezone.now()
        account.save(update_fields=["password_hash", "credential_created_at", "updated_at"])
        self._log("credential_reset", account.username, "A new access code was generated.")
        return code

    def authenticate(self, *, username, access_code, client_ip=None, client_mac=""):
        now = timezone.now()
        account = self.router.access_accounts.filter(username=username).first()
        if (
            account is None
            or not account.is_active
            or (account.expires_at and account.expires_at <= now)
            or not check_password(access_code, account.password_hash)
        ):
            self._log("login", username, "Access denied.", False)
            raise RouterConnectionError("Invalid or inactive Wi-Fi access credentials.")
        if client_mac:
            for old_session in account.sessions.filter(is_active=True, client_mac__iexact=client_mac):
                self.disconnect(old_session, "Replaced by a new login from this device")
        session = RouterSession.objects.create(
            account=account,
            session_key=uuid.uuid4(),
            client_ip=client_ip,
            client_mac=client_mac,
        )
        self._log("login", username, "Simulated Wi-Fi session started.")
        return session

    def disconnect(self, session, reason="Customer logout"):
        session.is_active = False
        session.ended_at = timezone.now()
        session.disconnect_reason = reason
        session.save(update_fields=["is_active", "ended_at", "disconnect_reason"])
        self._log("disconnect", session.account.username, reason)

    def _log(self, command, target="", message="", succeeded=True):
        RouterCommandLog.objects.create(
            router=self.router,
            command=command,
            target=target,
            message=message,
            succeeded=succeeded,
        )


class MikroTikRouterBackend:
    def __init__(self, router):
        self.router = router

    def identity(self):
        return get_router_identity(self.router)

    def provision_account(self, **kwargs):
        raise RouterConnectionError("MikroTik account provisioning has not been enabled yet.")

    def suspend_account(self, username):
        raise RouterConnectionError("MikroTik account suspension has not been enabled yet.")

    def authenticate(self, **kwargs):
        raise RouterConnectionError("MikroTik captive-portal login has not been enabled yet.")

    def reset_access_code(self, account):
        raise RouterConnectionError("MikroTik credential reset has not been enabled yet.")

    def disconnect(self, session, reason="Disconnected"):
        raise RouterConnectionError("MikroTik session disconnection has not been enabled yet.")


def get_router_backend(router):
    if router.backend == Router.Backend.SIMULATED:
        return SimulatedRouterBackend(router)
    if router.backend == Router.Backend.MIKROTIK:
        return MikroTikRouterBackend(router)
    raise RouterConnectionError("Unsupported router backend.")


def test_router_connection(router):
    """Test either real or simulated hardware and persist sanitized status."""
    router.last_connection_check = timezone.now()
    try:
        router.router_identity = get_router_backend(router).identity()
        router.last_connection_ok = True
        router.last_connection_error = ""
    except RouterConnectionError as exc:
        router.last_connection_ok = False
        router.last_connection_error = str(exc)[:255]
        router.save(update_fields=["last_connection_check", "last_connection_ok", "last_connection_error"])
        from billing.notifications import notify_network_incident
        notify_network_incident(router, str(exc))
        raise
    router.save(update_fields=[
        "last_connection_check", "last_connection_ok", "last_connection_error", "router_identity",
    ])
    return router.router_identity


def disconnect_expired_sessions(*, now=None):
    """Disconnect active sessions whose router account expiry time has passed."""
    now = now or timezone.now()
    sessions = RouterSession.objects.filter(
        is_active=True,
        account__expires_at__lte=now,
    ).select_related("account__router")
    result = {"due": sessions.count(), "disconnected": 0, "failed": []}
    for session in sessions:
        try:
            get_router_backend(session.account.router).disconnect(session, "Access period expired")
            result["disconnected"] += 1
        except RouterConnectionError as exc:
            result["failed"].append({"session_id": session.pk, "error": str(exc)})
    return result
