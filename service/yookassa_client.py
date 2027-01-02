"""Apply HTTP timeouts to the YooKassa SDK's requests session."""

from functools import partial
import os

from yookassa import Payment
from yookassa.client import ApiClient


class TimedApiClient(ApiClient):
    def get_session(self):
        session = super().get_session()
        session.trust_env = False
        proxy = os.getenv("YOOKASSA_PROXY", "").strip()
        proxies = {"http": proxy, "https": proxy} if proxy else None
        session.request = partial(session.request, timeout=(5, 30), proxies=proxies)
        return session


class TimedPayment(Payment):
    def __init__(self):
        self.client = TimedApiClient()
