"""``_destination_code`` 500 on a malformed payload (QA #148, pre-existing).

A ``destination_position_code`` that is not a string (int, list, dict), or a
``source_payload`` that is not an object, made ``_destination_code`` raise
``AttributeError``, so ``GET /equipment/live.json`` answered 500.

The fix fails explicitly: a malformed value raises
``MalformedPositionCodeError`` (a ``ValidationError`` with its own code). It is
not silently read as "no code". Missing, ``None`` and blank codes stay "no
code", as before.
"""

from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.contrib.auth import get_user_model
from django.test import Client

from .services.dispatch import dispatch_next_operation
from .services.live_equipment import _destination_code, _transfer_place
from .test_live_equipment import LIVE_URL
from .test_handoffs import HandoffTestBase

try:
    from .services.live_equipment import MalformedPositionCodeError
except ImportError:  # main before the fix
    MalformedPositionCodeError = None

MALFORMED_CODES = [123, 4.5, True, ["BLOCK01-TL.01"], {"code": "BLOCK01-TL.01"}]
MALFORMED_PAYLOADS = ["BLOCK01-TL.01", ["BLOCK01-TL.01"], 7]


def op(payload):
    return SimpleNamespace(source_payload=payload)


class DestinationCodeUnitTests(HandoffTestBase):
    def assert_malformed(self, func, *args):
        self.assertIsNotNone(
            MalformedPositionCodeError,
            "MalformedPositionCodeError is not defined: malformed codes are not refused explicitly",
        )
        with self.assertRaises(MalformedPositionCodeError) as caught:
            func(*args)
        self.assertIsInstance(caught.exception, ValidationError)
        self.assertEqual(caught.exception.code, "malformed_position_code")

    def test_normal_code_is_stripped(self):
        self.assertEqual(
            _destination_code(op({"destination_position_code": " BLOCK01-TL.01 "})),
            "BLOCK01-TL.01",
        )

    def test_missing_none_and_blank_codes_are_no_code(self):
        for payload in (
            {},
            {"destination_position_code": None},
            {"destination_position_code": ""},
            {"destination_position_code": "   "},
            None,
        ):
            with self.subTest(payload=payload):
                self.assertIsNone(_destination_code(op(payload)))
        self.assertIsNone(_destination_code(None))

    def test_non_string_code_fails_explicitly(self):
        for value in MALFORMED_CODES:
            with self.subTest(value=value):
                self.assert_malformed(_destination_code, op({"destination_position_code": value}))

    def test_non_object_payload_fails_explicitly(self):
        for payload in MALFORMED_PAYLOADS:
            with self.subTest(payload=payload):
                self.assert_malformed(_destination_code, op(payload))

    def test_non_string_receiver_source_code_fails_explicitly(self):
        handoff = SimpleNamespace(
            giver_operation=op({}),
            receiver_operation=op({"source_position_code": 12}),
            transfer_position_id=None,
        )
        self.assert_malformed(_transfer_place, handoff)


class DestinationCodeLiveJsonTests(HandoffTestBase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(username="dispatcher", password="secret")
        self.client.force_login(self.user)
        dispatch_next_operation(self.order.pk)
        self.safe_client = Client(raise_request_exception=False)
        self.safe_client.force_login(self.user)

    def first_leg(self):
        return self.order.operations.order_by("sequence").first()

    def set_payload(self, operation, payload):
        operation.source_payload = payload
        operation.save(update_fields=["source_payload"])

    def assert_refused(self, response):
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response["Content-Type"], "application/json")
        body = response.json()
        self.assertEqual(body["code"], "malformed_position_code")
        self.assertIn("error", body)

    def test_live_json_is_200_for_valid_codes(self):
        self.assertEqual(self.client.get(LIVE_URL).status_code, 200)

    def test_live_json_refuses_non_string_destination_code(self):
        leg = self.first_leg()
        for value in MALFORMED_CODES:
            with self.subTest(value=value):
                payload = dict(leg.source_payload or {})
                payload["destination_position_code"] = value
                self.set_payload(leg, payload)
                self.assert_refused(self.safe_client.get(LIVE_URL))

    def test_live_json_refuses_non_object_source_payload(self):
        leg = self.first_leg()
        for payload in MALFORMED_PAYLOADS:
            with self.subTest(payload=payload):
                self.set_payload(leg, payload)
                self.assert_refused(self.safe_client.get(LIVE_URL))
