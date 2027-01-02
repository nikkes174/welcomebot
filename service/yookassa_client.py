"""Apply HTTP timeouts to the YooKassa SDK's requests session."""

from functools import partial

from yookassa import Payment
from yookassa.client import ApiClient


class TimedApiClient(ApiClient):
    def get_session(self):
        session = super().get_session()
        session.request = partial(session.request, timeout=(5, 30))
        return session


class TimedPayment(Payment):
    def __init__(self):
        self.client = TimedApiClient()
