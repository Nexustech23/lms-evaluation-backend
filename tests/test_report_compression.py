"""Inspect ASGI chunks before completion: buffered test clients hide this bug."""
import asyncio
import gzip

from app.core.report_compression import ReportGZipMiddleware


def test_progress_is_delivered_before_stream_finishes_with_gzip_accepted():
    async def scenario(path):
        messages = []
        first = b'event: progress\ndata: {"processed": 1}\n\n'

        async def app(scope, receive, send):
            await send({'type': 'http.response.start', 'status': 200,
                        'headers': [(b'content-type', b'text/event-stream; charset=utf-8')]})
            await send({'type': 'http.response.body', 'body': first, 'more_body': True})
            # Check at the point where the calculation would still be running.
            assert messages[-1]['body'] == first
            assert messages[-1]['more_body'] is True
            assert b'content-encoding' not in dict(messages[0]['headers'])
            await send({'type': 'http.response.body', 'body': b'event: complete\ndata: {}\n\n'})

        async def send(message): messages.append(message)
        await ReportGZipMiddleware(app, minimum_size=1024)(
            {'type': 'http', 'path': path, 'query_string': b'refresh=true',
             'headers': [(b'accept-encoding', b'gzip')]}, None, send)

    asyncio.run(scenario('/reports/attainment/stream'))
    asyncio.run(scenario('/reports/attainment/stream/'))


def test_normal_large_json_remains_compressed_and_non_http_passes_through():
    async def scenario():
        messages = []
        body = b'{"data":"' + b'a' * 3000 + b'"}'
        async def app(scope, receive, send):
            if scope['type'] != 'http':
                return await send({'type': 'websocket.accept'})
            await send({'type': 'http.response.start', 'status': 200,
                        'headers': [(b'content-type', b'application/json')]})
            await send({'type': 'http.response.body', 'body': body})
        async def send(message): messages.append(message)
        middleware = ReportGZipMiddleware(app, minimum_size=1024)
        await middleware({'type': 'http', 'path': '/reports/overview',
                          'headers': [(b'accept-encoding', b'gzip')]}, None, send)
        assert dict(messages[0]['headers'])[b'content-encoding'] == b'gzip'
        assert gzip.decompress(messages[1]['body']) == body
        messages.clear()
        await middleware({'type': 'websocket'}, None, send)
        assert messages == [{'type': 'websocket.accept'}]
    asyncio.run(scenario())
