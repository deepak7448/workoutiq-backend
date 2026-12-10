from app.clients.email import EmailMessage


class FakeEmailClient:
    """Keeps sent emails in memory so tests can read the code."""

    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.sent.append(message)

    def last_code(self, to: str, template: str = "verify_email") -> str:
        for message in reversed(self.sent):
            if message.to == to and message.template == template:
                return message.params["code"]
        raise AssertionError(f"no {template} email to {to}")
