"""Service: getname validation page (public, see docs/agents/getname-validation.md)

A schema's getname usually lives in the hospital's network, so only a browser
inside it can tell whether the names will show up. The admin project generates
a link (a row in public.schema_config_audit holding the hash of a secret); who
opens it runs the test in their own browser, with no login - the schema may not
have a single user yet. This service answers that page: what to test, the
getname token when the getname asks for one, and where the receipt goes (the
audit table and a support ticket).

Deliberately undecorated: there is no user to check a permission for. The token
in the link is the credential, and it never gives more than the three functions
below.
"""

import hashlib
import hmac
import ipaddress
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from markupsafe import escape

from config import Config
from exception.validation_error import ValidationError
from models.appendix import Memory, SchemaConfig, SchemaConfigAudit
from models.enums import MemoryEnum
from models.main import User, db
from models.requests.getname_validation_request import (
    GetnameValidationCheck,
    GetnameValidationResultRequest,
)
from repository import getname_validation_repository
from services import name_service, odoo_client
from utils import logger, status

# A tester retries while the network is being fixed, but the page is public:
# past this the link is spent and a new one has to be generated.
MAX_RUNS = 30
# Life of the getname token handed to the page: one lookup, made right away.
AUTH_TOKEN_SECONDS = 60
# The helpdesk is called while the page waits, behind a gateway that gives up
# at ~29s. The clock starts before the authentication; past the budget no call
# is started, and each call (the authentication included) has its own timeout:
# the worst case is the budget plus one call, well under the gateway's limit.
TICKET_BUDGET_SECONDS = 12
TICKET_CALL_TIMEOUT = 8
# What the app receives before the getname of a schema is configured (the
# default of auth_service is http://localhost/{idPatient}): localhost, no port.
# Admin's validation_unavailable mirrors this check (no link for a placeholder).
_PLACEHOLDER_HOST = "localhost"
_ID_FLAG = "{idPatient}"
# ODOO ticket type "Validação" (support_service.TICKET_TYPE_LABELS)
_TICKET_TYPE = 5

_STATUS_LABELS = {
    "passed": "Passou",
    "failed": "Falhou",
    "not_applicable": "Não se aplica",
    "warning": "Atenção",
    "skipped": "Não executado",
}

_CHECK_LABELS = {
    "config": "Configuração do getname",
    "environment": "Navegador",
    # settled before the getname is judged (see the doc: "The permission comes
    # before the getname")
    "permission": "Permissão de acesso à rede local (navegador)",
    "reachability": "Acesso ao getname",
    "health": "Serviço (health)",
    "database": "Banco de dados do hospital",
    "auth_config": "Autenticação configurada",
    "lookup": "Consulta de nome",
    "lookup_multiple": "Consulta de nomes em lote (listas)",
    # what the person saw when the page asked them to open the getname in a tab
    "manual": "O que apareceu ao abrir o getname em uma aba",
}

# The browser hides from the page why a connection failed and shows it in a
# tab: after a run that could not connect, the page asks what showed up there.
_OBSERVATION_LABELS = {
    "saw_getname_page": "A página do getname abriu",
    "saw_security_warning": "Aviso de segurança (certificado)",
    "saw_refused": "Conexão recusada",
    "saw_not_found": "Endereço não encontrado (DNS)",
    "saw_timeout": "Não respondeu",
}

# What each step found, in words: the page shows the person none of it (only the
# outcome and what to do), so the ticket is where a step is read. A code
# without a label here shows as it came.
_CODE_LABELS = {
    "resolved_by_backend": "Os nomes são resolvidos pelos servidores da NoHarm",
    "not_configured": "URL do getname não configurada",
    "mixed_content_risk": "O getname usa http e a página da NoHarm usa https",
    "local_network_denied": "Acesso à rede local bloqueado no navegador",
    "mixed_content": "Chamada http bloqueada a partir de uma página https",
    "unreachable": "Sem conexão com o getname",
    "timeout": "Sem resposta do getname",
    "cors": "O getname respondeu, mas recusa esta origem",
    "legacy_version": "Versão antiga do getname, sem health check",
    "http_error": "O getname respondeu com erro",
    "not_healthy": "A resposta não é de um getname saudável",
    "request_failed": "A consulta ao estado do getname falhou",
    "database_timeout": "O getname não respondeu sobre o banco de dados",
    "unhealthy": "O getname não consegue acessar o banco de dados",
    "not_available": "Não informado por esta versão do getname",
    "auth_disabled_on_getname": "A configuração pede autenticação, mas o getname não exige",
    "auth_required_by_getname": "O getname exige autenticação, mas a configuração não envia",
    "not_tested": "Não testado nesta configuração",
    "token_unavailable": "A NoHarm não conseguiu gerar o token do getname",
    "preflight_blocked": "O navegador bloqueou a consulta (CORS)",
    "lookup_timeout": "A consulta não respondeu",
    "found": "Consulta respondida",
    "not_found_as_expected": "Consulta respondida (paciente de teste inexistente, como esperado)",
    "token_refused": "O getname recusou o token da NoHarm",
    "unauthorized": "O getname recusou a consulta sem autenticação",
    "lookup_error": "A consulta retornou erro",
    "permission_pending": "O navegador ainda não recebeu a permissão de acesso à rede local",
    "permission_granted": "Permitida neste navegador",
    "permission_not_required": "Não foi necessária para este endereço",
    "custom_headers": (
        "A NoHarm usa cabeçalhos próprios neste getname, que a página de validação não testa"
    ),
    "answered": "Consulta respondida",
}

_DIAGNOSIS_LABELS = {
    "ok": "Getname acessível e funcionando",
    "not_applicable": "Os nomes deste schema são resolvidos pelos servidores da NoHarm",
    "not_configured": "URL do getname não configurada",
    "mixed_content": "Getname em http: o navegador bloqueia a chamada a partir de uma página https",
    "local_network_denied": "O navegador não permite que a NoHarm acesse a rede local",
    # (a page build from before the permission step sends this after it did
    # call the getname: the words hold for both)
    "permission_pending": (
        "A permissão de rede local do navegador ficou sem resposta: sem ela o teste "
        "não diz se o getname responde"
    ),
    "unreachable_timeout": "Sem resposta do getname: a rede deste computador não chega até ele",
    "unreachable": "Getname inacessível (DNS, conexão recusada ou certificado inválido)",
    "certificate": "O navegador não aceita o certificado https do getname",
    "certificate_accepted": "Funciona, mas só depois de aceitar o aviso de certificado no navegador",
    "connection_refused": "Conexão recusada: getname parado, em outra porta ou firewall rejeitando",
    "dns": "O computador não resolve o nome do servidor do getname (DNS)",
    "blocked_by_browser": "O getname abre em uma aba, mas o navegador bloqueia as chamadas da NoHarm",
    "cors": "Getname acessível, mas recusa chamadas da origem da NoHarm (CORS)",
    "http_error": "O getname respondeu com erro",
    "unhealthy_database": "O getname não consegue acessar o banco de dados do hospital",
    "auth_mismatch": "Tipo de autenticação da configuração diferente do getname instalado",
    "auth_secret_mismatch": "O getname recusou o token: o secret da configuração é diferente do instalado",
    "lookup_error": "A consulta de nome falhou no getname",
    "legacy_version": "Getname acessível, em uma versão antiga sem health check",
}


# What to ask the hospital's IT for, by diagnosis: (problem, request). The
# person running the test never contacts IT; the ticket carries the message for
# the NoHarm staff to send. {origin} is the site the browser calls from.
_IT_MESSAGES = {
    "local_network_denied": (
        "o navegador bloqueia o acesso de {origin} à rede local (Local Network Access).",
        "liberar {origin} na política LocalNetworkAccessAllowedForUrls do Chrome/Edge "
        "(LocalNetworkAllowedForUrls nas versões mais novas) nos computadores que usam a NoHarm.",
    ),
    "unreachable_timeout": (
        "o computador não recebe resposta do servidor do getname (tempo esgotado).",
        "liberar o acesso da rede dos computadores que usam a NoHarm ao servidor e à "
        "porta acima (firewall / roteamento).",
    ),
    "connection_refused": (
        "a conexão com o servidor do getname é recusada.",
        "confirmar que nenhum firewall rejeita conexões da rede dos computadores que "
        "usam a NoHarm para o servidor e a porta acima.",
    ),
    "dns": (
        "o nome do servidor do getname não é resolvido (DNS).",
        "fazer com que os computadores que usam a NoHarm resolvam o nome acima (DNS "
        "interno ou liberação do DNS externo).",
    ),
    "blocked_by_browser": (
        "o navegador bloqueia as chamadas de {origin} ao servidor do getname, embora o "
        "servidor abra normalmente em uma aba.",
        "verificar políticas do navegador, extensões ou antivírus que bloqueiem chamadas "
        "de {origin} a endereços da rede interna.",
    ),
    "unhealthy_database": (
        "o serviço de nomes da NoHarm (getname) não consegue conectar ao banco de dados "
        "do hospital.",
        "confirmar que o banco está no ar e que o usuário, a senha e a liberação de rede "
        "usados pelo getname continuam válidos.",
    ),
}


def _parse_token(token: str) -> tuple[int, str] | None:
    """Split a link token (``<id of the link row>-<secret>``)"""
    id_link, separator, secret = (token or "").partition("-")

    # ascii decimal only: isdigit() also takes characters int() refuses ("²")
    if (
        not separator
        or not (id_link.isascii() and id_link.isdecimal())
        or len(id_link) > 18
        or not secret
    ):
        return None

    return int(id_link), secret


def _expires_at(link: SchemaConfigAudit) -> datetime | None:
    """When a link stops working (None when the row has no valid date)"""
    try:
        expires_at = datetime.fromisoformat(str(link.extra.get("expires_at")))
    except ValueError:
        return None

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    return expires_at


def _resolve_link(
    token: str, lock: bool = False
) -> tuple[SchemaConfigAudit | None, str | None]:
    """The link a token opens, or why it opens none (``expired`` and
    ``exhausted`` are told apart only to who holds the right secret)."""
    parsed = _parse_token(token)
    if parsed is None:
        return None, None

    id_link, secret = parsed
    if lock:
        getname_validation_repository.lock_link(id_link=id_link)
    link = getname_validation_repository.get_link(id_link=id_link)
    if link is None:
        return None, None

    secret_hash = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(secret_hash, str(link.extra.get("token_hash", ""))):
        return None, None

    expires_at = _expires_at(link)
    if expires_at is None or expires_at <= datetime.now(tz=timezone.utc):
        return None, "expired"

    if getname_validation_repository.count_results(link) >= MAX_RUNS:
        return None, "exhausted"

    return link, None


def _require_link(token: str, lock: bool = False) -> SchemaConfigAudit:
    """The link of a token, or a 401 for the page to show as an invalid link"""
    link, _ = _resolve_link(token=token, lock=lock)

    if link is None:
        raise ValidationError(
            "Link de validação inválido ou expirado",
            "errors.unauthorizedUser",
            status.HTTP_401_UNAUTHORIZED,
        )

    return link


def _base_url(name_url: str) -> str | None:
    """Root of the getname behind a name url, where /health answers. None when
    the url is not something a browser can call."""
    try:
        parts = urlsplit(name_url)
    except ValueError:
        return None

    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None

    try:
        port = parts.port
    except ValueError:
        return None

    if parts.hostname == _PLACEHOLDER_HOST and port is None:
        return None

    # the getname may sit behind a path prefix: keep what comes before its route
    prefix = parts.path.split("patient-name")[0] if "patient-name" in parts.path else "/"
    # host and port only: user info in the url is a credential and stays here
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    netloc = f"{host}:{port}" if port else host

    return f"{parts.scheme}://{netloc}{prefix if prefix.endswith('/') else prefix + '/'}"


def _has_credentials(url: str) -> bool:
    """Whether a url carries something to authenticate with (user info, query
    parameters such as an api key): like the memory's headers, that is a
    credential and is not handed to an anonymous page"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return True

    return bool(parts.username or parts.password or parts.query)


def _test_plan(schema: str) -> dict:
    """What the page has to test for a schema: the same getname settings the
    logged-in app receives at login (auth_service), minus the headers."""
    schema_config = (
        db.session.query(SchemaConfig).filter(SchemaConfig.schemaName == schema).first()
    )
    getname_config = (
        schema_config.config.get("getname", {})
        if schema_config and schema_config.config
        else {}
    ) or {}
    getname_type = getname_config.get("type") or "default"

    # the schema is only known after the link (a public table) was read, and a
    # session's schema is set before its first query: translate this one query
    memory = (
        db.session.query(Memory)
        .filter(Memory.kind == MemoryEnum.GETNAME.value)
        .execution_options(schema_translate_map={None: schema})
        .first()
    )
    name_memory = (memory.value if memory else None) or {}

    plan = {
        "getnameType": "proxy" if getname_type == "getname-proxy" else getname_type,
        "mode": "browser",
        "baseUrl": None,
        "nameUrl": None,
        "multipleNameUrl": None,
        "lookup": "skip",
        "customHeaders": False,
    }

    # Admin's validation_unavailable mirrors the `backend` and `unconfigured`
    # branches below and generates no link for them: change both together.
    # the names come through the NoHarm backend: nothing for a browser to reach
    if plan["getnameType"] == "proxy" or name_memory.get("proxy"):
        plan["mode"] = "backend"
        return plan

    name_url = name_memory.get("value") or ""
    base_url = _base_url(name_url)
    if base_url is None:
        plan["mode"] = "unconfigured"
        return plan

    plan["baseUrl"] = base_url
    multiple_url = name_memory.get("multiple") or ""

    # The app authenticates with something of the memory - headers, or user
    # info / query parameters in the urls. Those are credentials of an older
    # setup and are never handed to an anonymous page: the lookups are left
    # out, and the page is told, since it cannot then judge the getname's
    # authentication by the type alone.
    if (
        name_memory.get("headers")
        or _has_credentials(name_url)
        or (multiple_url and _has_credentials(multiple_url))
    ):
        plan["customHeaders"] = True
        return plan

    plan["nameUrl"] = name_url if _ID_FLAG in name_url else None
    # the url the lists of patients use, when the schema has one
    plan["multipleNameUrl"] = multiple_url if _base_url(multiple_url) else None

    if plan["nameUrl"] or plan["multipleNameUrl"]:
        plan["lookup"] = "token" if plan["getnameType"] == "auth" else "open"

    return plan


def get_validation(token: str) -> dict:
    """What a link tests. An unknown, malformed, expired or spent token answers
    valid=False with HTTP 200: on a public page a bad link is an expected case,
    and one shape of answer separates nothing for who is guessing."""
    link, reason = _resolve_link(token=token)

    if link is None:
        return {"valid": False, "reason": reason}

    runs = getname_validation_repository.count_results(link)

    return {
        "valid": True,
        "schema": link.schemaName,
        "expiresAt": _expires_at(link).isoformat(),
        "runs": runs,
        "maxRuns": MAX_RUNS,
        **_test_plan(schema=link.schemaName),
    }


def get_auth_token(token: str) -> dict:
    """The getname token for the lookup step, only for a schema whose getname
    asks for one. It is the token a logged-in user of the schema gets from
    GET /names/auth-token, with half the life."""
    link = _require_link(token=token)
    plan = _test_plan(schema=link.schemaName)

    if plan["lookup"] != "token":
        raise ValidationError(
            "Este getname não usa token",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )

    return {
        "token": name_service.generate_schema_token(
            schema=link.schemaName, seconds=AUTH_TOKEN_SECONDS
        )
    }


def _check_extra(check: GetnameValidationCheck) -> dict:
    """A check as stored in the result row"""
    return {
        "id": check.id,
        "status": check.status,
        "code": check.code,
        "http_status": check.httpStatus,
        "duration_ms": check.durationMs,
        "detail": check.detail,
    }


def _client_ip(value: str | None) -> str | None:
    """The address a run was posted from, when it is one. It is the public
    address the request left the hospital with (its internet link, usually a
    NAT): the computer's address inside the hospital never reaches a server."""
    try:
        return str(ipaddress.ip_address((value or "").strip()))
    except ValueError:
        return None


# The browser permission a call to each kind of address needs (the frontend's
# PERMISSION_BY_SPACE); a browser from before the split reports one for both.
_PERMISSION_BY_SPACE = {
    "private": "local-network",
    "hostname": "local-network",
    "loopback": "loopback-network",
}
_LEGACY_PERMISSION = "local-network-access"


def _permission_state(environment: dict) -> str | None:
    """The browser's answer for the permission the getname's address needs, as
    the page read it at the end of the run; None when it needs none or the
    browser has no such permission"""
    name = _PERMISSION_BY_SPACE.get(environment.get("targetAddressSpace"))
    if name is None:
        return None

    permissions = environment.get("permissions") or {}

    return permissions.get(name, permissions.get(_LEGACY_PERMISSION))


def _permission_unanswered(extra: dict) -> bool:
    """Whether a run judged the getname with the browser's local network
    permission still unanswered: its permission step says so (the person said
    the browser asked nothing) or, for a page build without that step, the
    state the browser reported does. What the page could not call may then be
    the browser holding the request - unless the getname's own tab, which
    needs no permission, was silent too."""
    checks = extra["checks"]
    pending = any(
        check["id"] == "permission" and check["code"] == "permission_pending"
        for check in checks
    )

    return (pending or _permission_state(extra["environment"]) == "prompt") and not any(
        check["id"] == "manual" and check["code"] == "saw_timeout" for check in checks
    )


# What the staff reads before sending IT a message written while the permission
# had no answer, by diagnosis: the cause the message names is then in doubt.
_UNANSWERED_CAVEATS = {
    "unreachable_timeout": (
        "neste teste a permissão de rede local do navegador ainda estava sem "
        "resposta. A falta de resposta pode ser o navegador segurando a chamada, e "
        "não a rede: confirme com um teste em que a permissão apareça como permitida."
    ),
    "blocked_by_browser": (
        "neste teste a permissão de rede local do navegador ainda estava sem "
        "resposta, e essa é a causa mais provável do bloqueio. Antes de acionar a "
        "TI, peça a quem testou que permita o acesso à rede local no navegador e "
        "repita o teste."
    ),
}


def _it_message_html(plan: dict, extra: dict, client_ip: str | None) -> str:
    """The message the NoHarm staff can send to the hospital's IT, when the
    diagnosis is something IT has to act on; empty otherwise. The person who
    ran the test is not asked to contact anyone."""
    message = _IT_MESSAGES.get(extra["diagnosis"])
    if message is None or not plan["baseUrl"]:
        return ""

    server = urlsplit(plan["baseUrl"])
    port = server.port or (443 if server.scheme == "https" else 80)
    # The site IT is asked to allow is the app's own address, from the
    # configuration - never the origin the page posted, which anyone holding
    # the link can write (that one is shown in the receipt, as data).
    origin = (Config.MAIL_HOST or "").rstrip("/") or "o site da NoHarm"
    problem, request = (text.format(origin=origin) for text in message)

    lines = [
        "Olá! Estamos validando o acesso ao serviço de nomes da NoHarm (getname) e o "
        "teste feito em um computador do hospital falhou.",
        "",
        f"Problema: {problem}",
        f"Servidor do getname: {server.hostname}, porta {port} ({server.scheme})",
        f"Site que faz as chamadas: {origin}",
        f"O que precisamos: {request}",
    ]
    browser = " em ".join(
        value
        for value in (
            extra["environment"].get("browser"),
            extra["environment"].get("platform"),
        )
        if value
    )
    if browser or client_ip:
        lines.append("")
    if browser:
        lines.append(f"Navegador usado no teste: {browser}.")
    if client_ip:
        lines += [
            f"O teste saiu para a internet pelo IP público {client_ip} (o endereço "
            "interno do computador não é visível para a NoHarm).",
        ]

    caveat = ""
    if extra["diagnosis"] in _UNANSWERED_CAVEATS and _permission_unanswered(extra):
        caveat = (
            "<p><strong>Antes de enviar:</strong> "
            f"{_UNANSWERED_CAVEATS[extra['diagnosis']]}</p>"
        )

    return (
        "<h4>Mensagem sugerida para a TI do hospital</h4>"
        "<p>Quem executou o teste não foi orientado a procurar a TI: o contato é "
        "nosso.</p>"
        f"{caveat}"
        f"<blockquote>{'<br/>'.join(str(escape(line)) for line in lines)}</blockquote>"
    )


def _code_label(code: str | None) -> str:
    """What a step found, in words (what the person saw in a tab, or what the
    page's test ran into), followed by the code itself: two codes may read the
    same, and the code is what admin lists the result by"""
    if not code:
        return "-"

    label = _OBSERVATION_LABELS.get(code) or _CODE_LABELS.get(code)

    return f"{label} ({code})" if label else code


def _receipt_html(
    schema: str, plan: dict, extra: dict, run: int, client_ip: str | None = None
) -> str:
    """The receipt of a run, for the ticket. Every value typed by the page is
    escaped: the page is public and this is rendered by the helpdesk."""
    environment = extra["environment"]
    diagnosis = extra["diagnosis"]
    permissions = ", ".join(
        f"{name}: {state}" for name, state in (environment.get("permissions") or {}).items()
    )

    summary = [
        ("Schema", schema),
        ("Resultado", _STATUS_LABELS.get(extra["status"], extra["status"])),
        ("Diagnóstico", _DIAGNOSIS_LABELS.get(diagnosis, diagnosis or "-")),
        ("Execução", f"{run} de {MAX_RUNS} (link {extra['link_id']})"),
        ("Tipo do getname", plan["getnameType"]),
        ("URL testada", plan["baseUrl"] or "-"),
        ("Versão do getname", environment.get("getnameVersion") or "-"),
        ("Origem informada pela página", environment.get("pageOrigin") or "-"),
        ("IP público de quem testou", client_ip or "-"),
        ("Navegador", environment.get("browser") or "-"),
        ("Sistema operacional", environment.get("platform") or "-"),
        ("User agent", environment.get("userAgent") or "-"),
        ("Endereço do getname", environment.get("targetAddressSpace") or "-"),
        ("Permissões de rede local", permissions or "-"),
    ]

    rows = "".join(
        f"<tr><td><strong>{escape(label)}</strong></td><td>{escape(value)}</td></tr>"
        for label, value in summary
    )
    checks = "".join(
        "<tr>"
        f"<td>{escape(_CHECK_LABELS.get(check['id'], check['id']))}</td>"
        f"<td>{escape(_STATUS_LABELS.get(check['status'], check['status']))}</td>"
        f"<td>{escape(_code_label(check['code']))}</td>"
        f"<td>{escape(check['http_status'] if check['http_status'] is not None else '-')}</td>"
        f"<td>{escape(check['duration_ms'] if check['duration_ms'] is not None else '-')}</td>"
        f"<td>{escape(check['detail'] or '')}</td>"
        "</tr>"
        for check in extra["checks"]
    )

    return (
        "<h4>Validação do getname</h4>"
        "<p>Teste executado no navegador de quem abriu o link de validação, sem "
        "login. Os dados abaixo foram informados pela página.</p>"
        f"<table>{rows}</table>"
        "<h4>Etapas</h4>"
        "<table><tr><th>Etapa</th><th>Resultado</th><th>O que encontrou (código)</th>"
        "<th>HTTP</th><th>ms</th><th>Detalhe</th></tr>"
        f"{checks}</table>"
        f"{_it_message_html(plan=plan, extra=extra, client_ip=client_ip)}"
    )


def _ticket_marker(link: SchemaConfigAudit) -> str:
    """What ties a ticket to its link in the helpdesk itself, so the ticket is
    found again even when no result row recorded it"""
    return f"(link {link.id})"


def _ticket_title(link: SchemaConfigAudit, result_status: str) -> str:
    """Title of the ticket of a link; follows the latest run"""
    return (
        f"[Validação] Getname {link.schemaName} {_ticket_marker(link)}: "
        f"{_STATUS_LABELS.get(result_status, result_status)}"
    )


def _within_budget(client, deadline: float):
    """The helpdesk client, refusing to start a call once the time is spent
    (``deadline`` is a ``time.monotonic()`` timestamp)"""

    def execute(**kwargs):
        """One helpdesk call, if there is still time for it"""
        if time.monotonic() > deadline:
            raise TimeoutError("helpdesk time budget spent")
        return client(**kwargs)

    return execute


def _find_ticket(client, link: SchemaConfigAudit) -> dict | None:
    """A ticket this link already opened that no result row knows about: the
    request that opened it died before saving (a slow helpdesk, a timeout).
    Without this the next run would open a second one."""
    found = client(
        model="helpdesk.ticket",
        action="search_read",
        payload=[
            [
                ["x_studio_schema_1", "=", link.schemaName],
                ["name", "like", _ticket_marker(link)],
            ]
        ],
        options={"fields": ["id", "ticket_ref"], "limit": 1},
    )
    # no answer (the client returns None on a timeout) is not "no ticket":
    # taking it for one would open the duplicate this search exists to prevent
    if found is None:
        raise TimeoutError("helpdesk did not answer the search for the link's ticket")
    if not found:
        return None

    return {
        "ticket_id": found[0]["id"],
        "ticket_ref": str(found[0].get("ticket_ref") or found[0]["id"]),
    }


def _open_ticket(client, link: SchemaConfigAudit, title: str, receipt: str) -> dict:
    """Open the ticket of a link, requested by who generated it"""
    ticket = {
        "name": title,
        "description": receipt,
        "x_studio_schema_1": link.schemaName,
        "x_studio_tipo_chamado": _TICKET_TYPE,
        "team_id": 1,
    }

    creator = db.session.query(User).filter(User.id == link.createdBy).first()
    if creator is not None:
        partner = client(
            model="res.partner",
            action="search_read",
            payload=[[["email", "=", creator.email]]],
            options={"fields": ["id"]},
        )
        if partner and partner[0].get("id") is not None:
            ticket["partner_id"] = partner[0]["id"]
        else:
            ticket["partner_name"] = creator.name
            ticket["partner_email"] = creator.email

    created = client(
        model="helpdesk.ticket",
        action="web_save",
        payload=[[], ticket],
        options={"specification": {}},
    )
    if not created:
        return {}

    id_ticket = created[0]["id"]
    # the ticket exists from here on: failing to read its reference must not
    # leave it unrecorded
    try:
        saved = client(
            model="helpdesk.ticket",
            action="search_read",
            payload=[[["id", "=", id_ticket]]],
            options={"fields": ["id", "ticket_ref"], "limit": 1},
        )
    except Exception:  # pylint: disable=broad-exception-caught
        saved = None

    return {
        "ticket_id": id_ticket,
        "ticket_ref": str(saved[0].get("ticket_ref") or id_ticket) if saved else str(id_ticket),
    }


def _update_ticket(client, ticket: dict, title: str, receipt: str) -> None:
    """A new run of a link that already has a ticket: the receipt goes in as a
    note and the title follows the latest result"""
    client(
        model="mail.message",
        action="create",
        payload=[
            {
                "message_type": "comment",
                "body": receipt,
                "model": "helpdesk.ticket",
                "res_id": ticket["ticket_id"],
                "subtype_id": 2,
            }
        ],
        options={},
    )
    client(
        model="helpdesk.ticket",
        action="write",
        payload=[[ticket["ticket_id"]], {"name": title}],
        options={},
    )


def _register_ticket(
    link: SchemaConfigAudit, recorded: dict | None, title: str, receipt: str
) -> dict:
    """One ticket per link: the first run opens it, the others add a note.
    ``recorded`` is the ticket the link already has a row for, if any; without
    one, the helpdesk is searched for a ticket of this link that was opened and
    never recorded. The helpdesk failing leaves the run without a ticket - it is
    already saved - and the next run tries again."""
    ticket = recorded
    # the clock starts before the authentication: it can be the slow call
    deadline = time.monotonic() + TICKET_BUDGET_SECONDS

    try:
        client = odoo_client.get_client(
            context="getname validation", timeout=TICKET_CALL_TIMEOUT
        )
        if client is None:
            return ticket or {}

        client = _within_budget(client, deadline=deadline)
        if ticket is None:
            ticket = _find_ticket(client=client, link=link)
        if ticket is None:
            return _open_ticket(client=client, link=link, title=title, receipt=receipt)

        _update_ticket(client=client, ticket=ticket, title=title, receipt=receipt)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.backend_logger.warning(
            "getname validation: ticket not registered for schema %s",
            link.schemaName,
            exc_info=True,
        )

    return ticket or {}


def _ticket_of_old_runs(previous: list[SchemaConfigAudit]) -> dict | None:
    """The ticket of a link whose runs were saved before the ticket had a row
    of its own: the first of them that carries one."""
    return next(
        (
            {
                "ticket_id": result.extra["ticket_id"],
                "ticket_ref": result.extra.get("ticket_ref"),
            }
            for result in previous
            if (result.extra or {}).get("ticket_id")
        ),
        None,
    )


def _record_ticket(link: SchemaConfigAudit, id_result: int, ticket: dict) -> dict:
    """Write the ticket row of a link that has none, and return the ticket the
    link is left with. Under the link's lock again (saving the run released
    it), so two runs that both met the link without a ticket leave one row: the
    second finds the first's and answers with it, even when each opened a
    ticket of its own. The run is already saved and the ticket already exists
    in the helpdesk: a failure here is logged and does not fail the run - the
    next one finds the ticket by its marker."""
    schema = link.schemaName

    try:
        getname_validation_repository.lock_link(id_link=link.id)
        recorded = getname_validation_repository.get_ticket(link)
        if recorded is None:
            getname_validation_repository.add_ticket(
                link=link, id_result=id_result, ticket=ticket
            )
            return ticket

        if recorded["ticket_id"] != ticket["ticket_id"]:
            logger.backend_logger.warning(
                "getname validation: a second ticket was opened for a link of schema %s",
                schema,
            )
        return recorded
    except Exception:  # pylint: disable=broad-exception-caught
        db.session.rollback()
        logger.backend_logger.warning(
            "getname validation: ticket row not saved for schema %s",
            schema,
            exc_info=True,
        )

    return ticket


def save_result(
    token: str,
    request_data: GetnameValidationResultRequest,
    client_ip: str | None = None,
) -> dict:
    """Save the receipt of a run and put it on the ticket of the link.

    ``client_ip`` (the address the run was posted from) goes to the ticket
    only, for who talks to the hospital's IT: it is not kept in the result row,
    which the admin project lists."""
    # The lock makes two runs of one link queue here, so a link never goes past
    # MAX_RUNS. It is held only until the run is saved: the helpdesk is slow,
    # and a second run of the link must not wait on it holding a connection.
    link = _require_link(token=token, lock=True)
    previous = getname_validation_repository.list_results(link)
    plan = _test_plan(schema=link.schemaName)

    checks = [_check_extra(check) for check in request_data.checks]
    # the verdict is recomputed: a run with a failed step never counts as passed
    result_status = (
        "failed"
        if any(check["status"] == "failed" for check in checks)
        else request_data.status
    )

    extra = {
        "link_id": link.id,
        "status": result_status,
        "diagnosis": request_data.diagnosis,
        "getname_type": plan["getnameType"],
        "base_url": plan["baseUrl"],
        "checks": checks,
        "environment": request_data.environment.model_dump(),
    }
    run = len(previous) + 1
    # The ticket of the link is in its ticket row. A link that had runs before
    # that row existed has it on those runs: it goes on being its ticket, and
    # gets its row now.
    ticket_row = getname_validation_repository.get_ticket(link)
    recorded = ticket_row or _ticket_of_old_runs(previous)

    # The run is saved and committed BEFORE the helpdesk is called: whatever
    # happens there (a timeout, the request being cut by the gateway), the run
    # is not lost. The commit also releases the lock on the link.
    id_result = getname_validation_repository.add_result(link=link, extra=extra).id
    db.session.commit()

    ticket = _register_ticket(
        link=link,
        recorded=recorded,
        title=_ticket_title(link=link, result_status=result_status),
        receipt=_receipt_html(
            schema=link.schemaName,
            plan=plan,
            extra=extra,
            run=run,
            client_ip=_client_ip(client_ip),
        ),
    )
    # The table takes INSERT only, so the ticket is a row of its own, written
    # the first time the link has one (opened now, found in the helpdesk, or
    # carried by its older runs).
    if ticket.get("ticket_id") and ticket_row is None:
        ticket = _record_ticket(link=link, id_result=id_result, ticket=ticket)

    return {
        "saved": True,
        "status": result_status,
        "ticket": ticket.get("ticket_ref"),
        "runs": run,
        "maxRuns": MAX_RUNS,
    }
