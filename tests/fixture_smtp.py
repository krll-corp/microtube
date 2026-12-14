import json
import ssl
from urllib.request import Request, urlopen


class SMTP:
    def __init__(self, host, port, *, timeout):
        assert (host, port) == ("smtp.gmail.com", 587)
        self.encrypted = False
        self.sender = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def starttls(self, *, context):
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        self.encrypted = True

    def login(self, username, password):
        assert self.encrypted and (username, password) == ("fixture@example.invalid", "fixture")
        self.sender = username

    def send_message(self, message):
        assert self.sender and message["From"].addresses[0].addr_spec == self.sender
        mail = {"to": message["To"].addresses[0].addr_spec, "subject": message["Subject"], "text": message.get_content()}
        request = Request("http://backend-ai-text:4001/emails", data=json.dumps(mail).encode(),
                          headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=5):
            pass
