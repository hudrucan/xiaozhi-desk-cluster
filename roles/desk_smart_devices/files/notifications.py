"""Best-effort, owner-scoped notifications through the management VIP."""
import asyncio
from email.header import Header
from http.client import HTTPException
import ipaddress
import logging
import re
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from lease import clock


def validate_ntfy(config):
    if config == {}:
        return
    if not isinstance(config, dict) or set(config) != {'base_url', 'token'}:
        raise ValueError('Invalid ntfy configuration')
    base_url, token = config['base_url'], config['token']
    match = re.fullmatch(r'http://(192\.168\.1\.[0-9]{1,3}):2586', base_url) if isinstance(base_url, str) else None
    if not match or not isinstance(token, str) or not re.fullmatch('[A-Za-z0-9]{32}', token):
        raise ValueError('Invalid ntfy URL or token')
    try:
        ipaddress.IPv4Address(match[1])
    except ValueError:
        raise ValueError('Invalid ntfy VIP') from None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Notifications:
    def __init__(self, config):
        self.url = config['base_url'] + '/desk-events'
        self.token = config['token']
        self.queue = asyncio.Queue(maxsize=16)
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def enqueue(self, controller, generation, name, message, expires):
        try:
            self.queue.put_nowait((controller, generation, name, message, expires))
        except asyncio.QueueFull:
            logging.warning('Smart devices ntfy queue full; dropping notification')

    def publish(self, controller, generation, name, message, expires):
        if not controller.owned() or controller.generation != generation or clock() >= expires:
            return
        title = ''.join(ch if ch.isprintable() else ' ' for ch in str(name))
        title = ' '.join(title.split())[:128]
        if not title.isascii():
            title = Header(title, 'utf-8', maxlinelen=1024).encode()
        request = Request(self.url, data=message.encode('utf-8'), headers={
            'Authorization': 'Bearer ' + self.token,
            'Title': title,
            'Content-Type': 'text/plain; charset=utf-8',
        }, method='POST')
        try:
            with self.opener.open(request, timeout=2):
                pass
        except (OSError, ValueError, HTTPException) as error:
            # Exceptions can carry HTTP request details. Log only the class.
            if hasattr(error, 'close'):
                error.close()
            logging.warning('Smart devices ntfy delivery failed (%s)', type(error).__name__)

    async def run(self):
        while True:
            event = await self.queue.get()
            try:
                await asyncio.to_thread(self.publish, *event)
            finally:
                self.queue.task_done()
