"""A small DevTools client for the headless browser tests. Pages and responses are made up by the test itself (Fetch.fulfillRequest),
nothing is fetched from the network.

Requires: pip install websocket-client
"""
import base64
import json
import time

import websocket


class CDP:
    def __init__(self, url):
        self.ws = websocket.create_connection(url, timeout=1, suppress_origin=True,
                                              http_no_proxy=['127.0.0.1', 'localhost'])
        self.serial = 0
        self.replies = {}
        self.requests = {}
        self.failures = []

    def send(self, method, params=None):
        self.serial += 1
        self.ws.send(json.dumps({'id': self.serial, 'method': method, 'params': params or {}}))
        return self.serial

    def pump(self):
        try:
            message = json.loads(self.ws.recv())
        except websocket.WebSocketTimeoutException:
            return
        if 'id' in message:
            self.replies[message['id']] = message
            return
        params = message.get('params', {})
        if message.get('method') == 'Fetch.requestPaused':
            document = params.get('resourceType') == 'Document'
            body = '<!doctype html><title>Offline privacy fixture</title>' if document else '{}'
            self.send('Fetch.fulfillRequest', {
                'requestId': params['requestId'], 'responseCode': 200,
                'responseHeaders': [
                    {'name': 'Content-Type', 'value': 'text/html' if document else 'application/json'},
                    {'name': 'Access-Control-Allow-Origin', 'value': '*'},
                    {'name': 'Access-Control-Allow-Methods', 'value': 'GET, POST, OPTIONS'},
                ],
                'body': base64.b64encode(body.encode()).decode(),
            })
        elif message.get('method') == 'Network.requestWillBeSent':
            self.requests[params['requestId']] = params['request']['url']
        elif message.get('method') == 'Network.loadingFailed':
            self.failures.append((self.requests.get(params['requestId']), params['errorText']))

    def call(self, method, params=None):
        ident = self.send(method, params)
        deadline = time.monotonic() + 20
        while ident not in self.replies and time.monotonic() < deadline:
            self.pump()
        response = self.replies.pop(ident, None)
        if response is None or 'error' in response:
            raise RuntimeError((method, response))
        return response['result']

    def evaluate(self, expression):
        result = self.call('Runtime.evaluate', {
            'expression': expression, 'awaitPromise': True, 'returnByValue': True,
        })
        if 'exceptionDetails' in result:
            raise RuntimeError(result['exceptionDetails'])
        return result['result'].get('value')

    def navigate(self, url):
        self.call('Page.navigate', {'url': url})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.evaluate('location.href') == url:
                return
        raise RuntimeError('Synthetic navigation timed out')
