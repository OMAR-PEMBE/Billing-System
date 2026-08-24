from datetime import timedelta

from django.contrib.auth.hashers import check_password
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from accounts.models import Business

from .backends import disconnect_expired_sessions, SimulatedRouterBackend, get_router_backend, test_router_connection
from .models import Location, Router, RouterCommandLog, RouterSession
from .routeros import RouterConnectionError
from .routeros import _encode_length


class RouterOSProtocolTests(SimpleTestCase):
    def test_encodes_short_word_length(self):
        self.assertEqual(_encode_length(5), b"\x05")

    def test_encodes_two_byte_word_length(self):
        self.assertEqual(_encode_length(0x80), b"\x80\x80")

    def test_encodes_four_byte_word_length(self):
        self.assertEqual(_encode_length(0x200000), b"\xE0\x20\x00\x00")


class SimulatedRouterBackendTests(TestCase):
    def setUp(self):
        business = Business.objects.create(name="Demo ISP", business_code="DEMO", phone="0700000000")
        location = Location.objects.create(business=business, name="Test site")
        self.router = Router.objects.create(
            location=location,
            name="Development router",
            backend=Router.Backend.SIMULATED,
        )
        self.backend = get_router_backend(self.router)

    def test_connection_check_needs_no_physical_router(self):
        identity = test_router_connection(self.router)
        self.router.refresh_from_db()
        self.assertEqual(identity, "Simulator: Development router")
        self.assertTrue(self.router.last_connection_ok)

    def test_provisions_and_suspends_account(self):
        account = self.backend.provision_account(
            username="PORTAL-001",
            download_speed_mbps=10,
            upload_speed_mbps=5,
            expires_at=timezone.now() + timedelta(days=1),
        )
        self.assertTrue(account.is_active)
        self.assertEqual(self.backend.active_accounts().count(), 1)
        self.assertTrue(self.backend.suspend_account("PORTAL-001"))
        account.refresh_from_db()
        self.assertFalse(account.is_active)
        self.assertEqual(RouterCommandLog.objects.count(), 3)

    def test_reprovision_updates_existing_account(self):
        self.backend.provision_account(username="customer", download_speed_mbps=5, upload_speed_mbps=2)
        account = self.backend.provision_account(username="customer", download_speed_mbps=20, upload_speed_mbps=10)
        self.assertEqual(self.router.access_accounts.count(), 1)
        self.assertEqual(account.download_speed_mbps, 20)

    def test_new_account_gets_one_time_access_code(self):
        account = self.backend.provision_account(username="wifi-user", download_speed_mbps=5, upload_speed_mbps=2)
        self.assertTrue(hasattr(account, "generated_access_code"))
        self.assertTrue(check_password(account.generated_access_code, account.password_hash))

    def test_valid_credentials_start_and_disconnect_session(self):
        account = self.backend.provision_account(username="wifi-user", download_speed_mbps=5, upload_speed_mbps=2)
        session = self.backend.authenticate(
            username="wifi-user",
            access_code=account.generated_access_code,
            client_ip="127.0.0.1",
            client_mac="AA:BB:CC:DD:EE:FF",
        )
        self.assertTrue(session.is_active)
        self.backend.disconnect(session)
        session.refresh_from_db()
        self.assertFalse(session.is_active)
        self.assertIsNotNone(session.ended_at)

    def test_invalid_access_code_is_rejected(self):
        self.backend.provision_account(username="wifi-user", download_speed_mbps=5, upload_speed_mbps=2)
        with self.assertRaises(RouterConnectionError):
            self.backend.authenticate(username="wifi-user", access_code="wrong")
        self.assertEqual(RouterSession.objects.count(), 0)

    def test_suspension_disconnects_active_sessions(self):
        account = self.backend.provision_account(username="wifi-user", download_speed_mbps=5, upload_speed_mbps=2)
        session = self.backend.authenticate(username="wifi-user", access_code=account.generated_access_code)
        self.backend.suspend_account("wifi-user")
        session.refresh_from_db()
        self.assertFalse(session.is_active)
        self.assertEqual(session.disconnect_reason, "Account suspended")

    def test_same_device_login_replaces_previous_session(self):
        account = self.backend.provision_account(username="wifi-user", download_speed_mbps=5, upload_speed_mbps=2)
        first = self.backend.authenticate(
            username="wifi-user", access_code=account.generated_access_code, client_mac="AA:BB:CC:DD:EE:FF"
        )
        second = self.backend.authenticate(
            username="wifi-user", access_code=account.generated_access_code, client_mac="aa:bb:cc:dd:ee:ff"
        )
        first.refresh_from_db()
        self.assertFalse(first.is_active)
        self.assertTrue(second.is_active)

    def test_expired_session_sweeper_disconnects_session(self):
        account = self.backend.provision_account(
            username="wifi-user",
            download_speed_mbps=5,
            upload_speed_mbps=2,
            expires_at=timezone.now() + timedelta(minutes=1),
        )
        session = self.backend.authenticate(username="wifi-user", access_code=account.generated_access_code)
        result = disconnect_expired_sessions(now=timezone.now() + timedelta(minutes=2))
        session.refresh_from_db()
        self.assertEqual(result["disconnected"], 1)
        self.assertFalse(session.is_active)
