"""Tests for the booking lifecycle and the payment guardrail."""

from __future__ import annotations

import unittest

from cine.adapters.mock import MockAdapter
from cine.booking import MockBooking, PaymentMethod


class TestPaymentMethod(unittest.TestCase):
    def test_rejects_a_card_number(self):
        with self.assertRaises(ValueError):
            PaymentMethod("saved_card", token="4111 1111 1111 1111")

    def test_rejects_a_card_number_without_spaces(self):
        with self.assertRaises(ValueError):
            PaymentMethod("saved_card", token="4111111111111111")

    def test_accepts_a_site_token(self):
        method = PaymentMethod("saved_card", token="tok_9f3ab2")
        self.assertEqual(method.token, "tok_9f3ab2")

    def test_rejects_unknown_kind(self):
        with self.assertRaises(ValueError):
            PaymentMethod("cash")


class TestMockBooking(unittest.TestCase):
    def setUp(self):
        self.show = MockAdapter().list_showtimes()[0]
        self.booking = MockBooking(polls_until_paid=2)

    def test_reserve_creates_a_timed_hold(self):
        reservation = self.booking.reserve(self.show, ["I10", "I11"])
        self.assertEqual(reservation.status, "held")
        self.assertEqual(reservation.seats, ["I10", "I11"])
        self.assertIsNotNone(reservation.expires_at)
        self.assertEqual(reservation.total, "13.00")

    def test_handoff_then_confirm(self):
        reservation = self.booking.reserve(self.show, ["I10"])
        reservation = self.booking.pay(reservation, PaymentMethod("handoff"))
        self.assertEqual(reservation.status, "pending_payment")
        self.assertIn("checkout", reservation.payment_url)
        reservation = self.booking.poll(reservation)
        self.assertFalse(reservation.is_final)
        reservation = self.booking.poll(reservation)
        self.assertEqual(reservation.status, "paid")
        self.assertTrue(reservation.is_final)

    def test_saved_card_is_immediate(self):
        reservation = self.booking.reserve(self.show, ["I10"])
        reservation = self.booking.pay(
            reservation, PaymentMethod("saved_card", token="tok_abc")
        )
        self.assertEqual(reservation.status, "paid")
        self.assertIsNone(reservation.payment_url)


if __name__ == "__main__":
    unittest.main()
