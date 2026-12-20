"""Browser and transport boundaries for a loopback-only, single-user app."""
from http.cookies import CookieError, SimpleCookie
import ipaddress
import logging
import secrets
import re
from urllib.parse import urlsplit
from urllib.parse import parse_qs

from fastapi import HTTPException
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, RedirectResponse

from app.core.file_security import MAX_CLONE_BYTES, MAX_MEDIA_BYTES


logger = logging.getLogger(__name__)


def _is_public_shell_request(path: str, method: str) -> bool:
    """Allow the read-only files required to render an explicitly opened UI."""
    if method not in ('GET', 'HEAD'):
        return False
    if path in ('/', '/subtitle-companion.svg'):
        return True
    if not path.startswith('/assets/'):
        return False
    return all(part not in ('', '.', '..') for part in path.removeprefix('/assets/').split('/'))


def _origin(value: str, *, referer: bool = False) -> tuple[str, str, int] | None:
    try:
        url = urlsplit(value)
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
            return None
        if not referer and (url.path or url.query or url.fragment):
            return None
        return url.scheme, url.hostname.lower(), url.port or (443 if url.scheme == 'https' else 80)
    except ValueError:
        return None


def _same_origin_with_normalized_port(
    supplied: tuple[str, str, int] | None,
    target: tuple[str, str, int],
    fetch_site: str,
) -> bool:
    """Tolerate a stripped loopback port only when the browser confirms same-origin."""
    return (
        fetch_site == 'same-origin'
        and target[0] == 'http'
        and target[2] != 80
        and supplied == ('http', target[1], 80)
    )


class LocalWebSecurityMiddleware:
    def __init__(self, app, session_token: str | None = None):
        self.app = app
        self.session_token = session_token

    def _has_session(self, headers: Headers) -> bool:
        if not self.session_token:
            return False
        cookie = SimpleCookie()
        try:
            cookie.load(headers.get('cookie', ''))
        except CookieError:
            return False
        value = cookie.get('video_translator_session')
        return value is not None and secrets.compare_digest(value.value, self.session_token)

    def _is_session_bootstrap(self, scope) -> bool:
        if not self.session_token or scope['method'] != 'GET' or scope['path'] != '/':
            return False
        try:
            query = parse_qs(scope.get('query_string', b'').decode('ascii'), keep_blank_values=True)
        except UnicodeDecodeError:
            return False
        values = query.get('session', [])
        return (
            len(query) == 1
            and len(values) == 1
            and secrets.compare_digest(values[0], self.session_token)
        )

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        path = scope['path']

        async def secure_send(message):
            if message['type'] == 'http.response.start':
                response_headers = MutableHeaders(scope=message)
                response_headers['X-Content-Type-Options'] = 'nosniff'
                response_headers['X-Frame-Options'] = 'DENY'
                response_headers['Referrer-Policy'] = 'no-referrer'
                response_headers['Cross-Origin-Resource-Policy'] = 'same-origin'
                if path.startswith(('/api/', '/video/', '/static/')):
                    response_headers['Cache-Control'] = 'no-store'
                if path.startswith(('/video/', '/static/uploads/', '/static/output/')):
                    # Uploaded/generated documents must never execute on the app origin.
                    response_headers['Content-Security-Policy'] = "default-src 'none'; sandbox; frame-ancestors 'none'"
            await send(message)

        async def reject(code, detail):
            await JSONResponse({'detail': detail}, status_code=code)(scope, receive, secure_send)

        try:
            address = ipaddress.ip_address(scope.get('client', ('', 0))[0])
            if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
                address = address.ipv4_mapped
            local = address.is_loopback
        except (ValueError, TypeError):
            local = False
        if not local:
            await reject(403, 'This application supports local access only')
            return
        hosts = headers.getlist('host')
        target = _origin(scope.get('scheme', 'http') + '://' + (hosts[0] if len(hosts) == 1 else ''))
        if target is None or target[1] not in ('127.0.0.1', 'localhost', '::1'):
            await reject(400, 'Invalid application host')
            return
        if self._is_session_bootstrap(scope):
            response = RedirectResponse('/', status_code=303)
            response.set_cookie(
                'video_translator_session',
                self.session_token,
                httponly=True,
                samesite='strict',
                path='/',
            )
            await response(scope, receive, secure_send)
            return
        has_session = self._has_session(headers)
        fetch_site = headers.get('sec-fetch-site', '')
        for name in ('origin', 'referer'):
            values = headers.getlist(name)
            if values:
                supplied = _origin(values[0], referer=name == 'referer') if len(values) == 1 else None
                same_origin = len(values) == 1 and (
                    supplied == target
                    or _same_origin_with_normalized_port(supplied, target, fetch_site)
                )
                if not same_origin and not has_session:
                    # Desktop launchers and reused browser tabs can preserve an
                    # opaque or alternate-loopback opener for UI subresources.
                    # The shell is immutable and contains no user data; APIs and
                    # generated media continue to require an exact origin.
                    if len(values) != 1 or not _is_public_shell_request(path, scope['method']):
                        logger.warning(
                            'Rejected local browser request: reason=%s expected=%s supplied=%s fetch_site=%s method=%s',
                            name,
                            target,
                            supplied if len(values) == 1 else 'multiple',
                            fetch_site if fetch_site in ('same-origin', 'same-site', 'cross-site', 'none') else 'other',
                            scope['method'],
                        )
                        await reject(403, 'Cross-origin requests are not allowed')
                        return
        if fetch_site in ('cross-site', 'same-site') and not has_session:
            # Some desktop webviews keep the opener's fetch-site classification for
            # the UI subresources. Only the immutable public shell may load in that
            # case; APIs and user media remain unavailable to another site.
            if not _is_public_shell_request(path, scope['method']):
                logger.warning(
                    'Rejected local browser request: reason=sec-fetch-site expected=same-origin supplied=%s method=%s',
                    fetch_site,
                    scope['method'],
                )
                await reject(403, 'Cross-origin requests are not allowed')
                return

        limit = 1024**2
        if path == '/api/transcribe':
            limit += MAX_MEDIA_BYTES
        elif path == '/api/dubbing/clone-sample':
            limit += MAX_CLONE_BYTES
        elif scope['method'] in ('POST', 'PUT') and re.fullmatch(
            r'/api/tasks/[^/]+/documents/[^/]+/(translation|dubbing)'
            + (r'/proof/(xlsx|json|srt)' if scope['method'] == 'POST' else ''), path
        ):
            # Review files and atomic multi-row edits, including multipart overhead.
            limit += 8 * 1024**2
        lengths = headers.getlist('content-length')
        if lengths:
            if len(lengths) != 1 or len(lengths[0]) > 20 or not lengths[0].isascii() or not lengths[0].isdigit():
                await reject(400, 'Invalid request length')
                return
            if int(lengths[0]) > limit:
                await reject(413, 'Request exceeds the upload size limit')
                return
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message['type'] == 'http.request':
                received += len(message.get('body', b''))
                if received > limit:
                    raise HTTPException(413, 'Request exceeds the upload size limit')
            return message

        await self.app(scope, limited_receive, secure_send)
