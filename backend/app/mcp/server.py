"""
FastMCP Server Implementation for Nexus AI.
Exposes Tools, Resources, and Prompts following official Model Context Protocol (MCP) standards.
Can run standalone or mount into FastAPI via SSE transport.
"""

try:
    from fastmcp import FastMCP
except ImportError:
    try:
        from mcp.server.mcpserver import MCPServer as FastMCP
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP
        except (ImportError, ModuleNotFoundError):

            class FastMCP:
                def __init__(self, name: str, **kwargs):
                    self.name = name
                    self.version = kwargs.get("version")

                def tool(self):
                    def decorator(fn):
                        return fn

                    return decorator

                def resource(self, uri: str):
                    def decorator(fn):
                        return fn

                    return decorator

                def prompt(self):
                    def decorator(fn):
                        return fn

                    return decorator

                def sse_app(self):
                    from fastapi import FastAPI

                    return FastAPI()


import ast
import json
import math
import operator

import structlog
from backend.app.core.config import settings

logger = structlog.get_logger(__name__)


def _authenticated_user_id():
    """The user id behind the current MCP request, or ``None``.

    The ``/mcp`` gate (``main.py::_MCPAuthMiddleware``) accepts a Bearer JWT,
    the ``nexus_access_token`` cookie, or the shared ``x-nexus-mcp-key``. Only
    the first two name a *user*; the shared key is a service credential with no
    user identity. Tools that take a user/conversation id must bind to this
    identity instead of trusting the argument -- otherwise any authenticated
    MCP client can act as any user. Returns ``None`` on the shared-key path, or
    when there is no HTTP request (stdio transport / import-time call).
    """
    from uuid import UUID

    from backend.app.core.exceptions import InvalidTokenError
    from backend.app.core.security import decode_token

    try:
        from fastmcp.server.dependencies import get_http_request

        request = get_http_request()
    except Exception:
        return None

    token = ""  # nosec B105 - empty initializer, not a credential; filled below
    authz = request.headers.get("Authorization", "")
    if authz.lower().startswith("bearer "):
        token = authz[7:].strip()
    else:
        token = request.cookies.get("nexus_access_token", "") or ""

    if not token:
        return None
    try:
        payload = decode_token(token)
    except InvalidTokenError:
        return None
    if payload.get("type") != "access":
        return None
    sub = payload.get("sub")
    if not sub:
        return None
    try:
        return UUID(str(sub))
    except Exception:
        return None


# Initialize FastMCP Server.
#
# Identity comes from settings so the name MCP clients see in the initialize
# handshake is configurable. It used to be the literal "Nexus-MCP-Server", which
# contradicted the "nexus-mcp" this same file reports from its server-info
# resource and the MCP_SERVER_NAME=nexus-mcp line in .env.example — three names
# for one server, none of them connected to configuration.
#
# `version` is passed only where the installed FastMCP accepts it. The fallback
# class above and the two legacy SDK import paths take a name alone, so a
# TypeError here degrades to the older call rather than breaking startup.
_MCP_IDENTITY = {"name": settings.MCP_SERVER_NAME, "version": settings.MCP_SERVER_VERSION}
try:
    mcp = FastMCP(**_MCP_IDENTITY)
except TypeError:
    logger.info("mcp_version_unsupported_falling_back_to_name_only", **_MCP_IDENTITY)
    mcp = FastMCP(_MCP_IDENTITY["name"])

_ALLOWED_MATH_NAMES = {n: getattr(math, n) for n in dir(math) if not n.startswith("_")}
# Remove or constrain functions that can consume large resources: factorial, comb,
# perm, prod and lcm/gcd (gcd is small; comb/perm/factorial/prod can explode).
_DISALLOWED_MATH_FUNCS = {
    "factorial",
    "comb",
    "perm",
    "prod",
    "lcm",
    "log1p",  # not a problem usually, but just in case; others vary
    "expm1",
}
_ALLOWED_MATH_NAMES = {name: fn for name, fn in _ALLOWED_MATH_NAMES.items() if name not in _DISALLOWED_MATH_FUNCS}


# ==========================================
# 1. FastMCP Tools
# ==========================================
@mcp.tool()
async def web_search(query: str, max_results: int = 5) -> str:
    """
    Search the web for up-to-date information, news, or articles.
    """
    from backend.app.services.tools.web_search import web_search_service

    results = await web_search_service.search(query=query, max_results=max_results)
    if not results:
        return f"No results found for query: '{query}'"
    return "\n\n".join([f"**{r['title']}**\n{r['snippet']}\n{r['url']}" for r in results])


@mcp.tool()
async def execute_python_code(code: str, timeout_seconds: int = 30) -> str:
    """
    Execute Python code in an isolated E2B microVM sandbox and capture stdout/stderr.

    Execution is routed through the shared ``tool_gateway`` so the poka-yoke
    banned-pattern screen, lifecycle hooks and per-caller rate limit all apply.
    This endpoint used to call the executor directly -- an unpoliced second route
    to arbitrary code execution that skipped every check the graph's ``tool_node``
    enforces. A direct, authenticated MCP call is an explicit client action, so it
    is treated as pre-approved; the ladder's approval gate exists to stop the
    *model* running code without a human's consent.
    """
    from uuid import UUID

    from backend.app.services.tools.tool_gateway import tool_gateway

    try:
        timeout = max(1, min(int(timeout_seconds), 30))
    except (TypeError, ValueError):
        timeout = 30

    caller_id = _authenticated_user_id() or UUID(int=0)
    result = await tool_gateway.execute_tool(
        tool_name="execute_python_code",
        arguments={"code": code, "timeout_seconds": timeout},
        user_id=caller_id,
        is_user_approved=True,
    )
    if result.get("status") != "success":
        return "Code execution failed: " + str(result.get("message") or result.get("error") or result.get("status"))
    res = result.get("result") or {}
    output = []
    if res.get("stdout"):
        output.append(f"Stdout:\n{res['stdout']}")
    if res.get("stderr"):
        output.append(f"Stderr:\n{res['stderr']}")
    if res.get("error"):
        output.append(f"Error:\n{res['error']}")
    return "\n".join(output) if output else "Code executed with no output."


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}

# CPU/memory DoS guard for the AST evaluator: `10**999999999` or
# `math.factorial(10**8)` would otherwise allocate a multi-gigabyte int.
_MAX_EXPONENT = 1000
_MAX_RESULT_MAGNITUDE = 10**1000  # ~1001 digits


def _check_result(value: float | int) -> float | int:
    """Reject non-finite or absurdly large computation results."""
    if isinstance(value, float):
        import math as _math

        if _math.isinf(value) or _math.isnan(value):
            raise ValueError("Result is not a finite number")
    if isinstance(value, (int, float)) and abs(value) > _MAX_RESULT_MAGNITUDE:
        raise ValueError("Result out of safe range")
    return value


def _safe_math_eval(expression: str) -> float | int:
    """
    Restricted AST interpreter for arithmetic expressions. Unlike eval(), this
    whitelists the parse tree node-by-node: only numeric literals, the four
    operators, unary signs, and known ``math`` names/functions are accepted.
    Attribute access, subscripts, comprehensions, imports and all dunder names
    are structurally impossible, so no sandbox escape vector exists.
    """
    if not expression or not expression.strip():
        raise ValueError("Empty expression")
    if len(expression) > 500:
        raise ValueError("Expression is too long (maximum 500 characters)")

    tree = ast.parse(expression, mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 100:
        raise ValueError("Expression is too complex (maximum 100 syntax nodes)")

    def _eval(node: ast.AST) -> float | int:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                return node.value
            raise ValueError("Only numeric constants are allowed")
        if isinstance(node, ast.BinOp):
            op_fn = _BIN_OPS.get(type(node.op))
            if op_fn is None:
                raise ValueError(f"Unsupported operator: {type(node.op).__name__}")
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Pow):
                if abs(right) > _MAX_EXPONENT:
                    raise ValueError(f"Exponent too large (max {_MAX_EXPONENT})")
                if abs(left) > 1e100:
                    raise ValueError("Base magnitude exceeds the supported limit")
                return _check_result(left**right)
            return _check_result(op_fn(left, right))
        if isinstance(node, ast.UnaryOp):
            op_fn = _UNARY_OPS.get(type(node.op))
            if op_fn is None:
                raise ValueError(f"Unsupported operator: {type(node.op).__name__}")
            return _check_result(op_fn(_eval(node.operand)))
        if isinstance(node, ast.Name):
            if node.id in _ALLOWED_MATH_NAMES:
                return _ALLOWED_MATH_NAMES[node.id]
            raise ValueError(f"Unknown symbol: {node.id}")
        if isinstance(node, ast.Call):
            if node.keywords:
                raise ValueError("Keyword arguments are not allowed")
            if not isinstance(node.func, ast.Name) or node.func.id not in _ALLOWED_MATH_NAMES:
                raise ValueError("Only math.* functions are allowed")
            fn = _ALLOWED_MATH_NAMES[node.func.id]
            if not callable(fn):
                raise ValueError(f"'{node.func.id}' is not a function")
            return _check_result(fn(*(_eval(arg) for arg in node.args)))
        raise ValueError(f"Unsupported expression element: {type(node).__name__}")

    return _check_result(_eval(tree))


@mcp.tool()
def calculate_expression(expression: str) -> str:
    """
    Safely evaluate a mathematical expression using a restricted AST interpreter
    (no eval/exec — attribute access, imports and dunders are impossible).
    """
    try:
        val = _safe_math_eval(expression)
        return f"Result: {val}"
    except Exception as exc:
        return f"Calculation error: {str(exc)}"


# ==========================================
# 2. FastMCP Resources
# ==========================================
@mcp.resource("nexus://system/status")
def get_system_status() -> str:
    """
    Get live system health and operational parameters.
    """
    import platform
    import time

    return (
        f"Nexus System Status: OPERATIONAL\n"
        f"OS: {platform.system()} {platform.release()}\n"
        f"Timestamp: {time.time()}\n"
        f"Free Tier Mode: Active\n"
        f"Primary Provider: Groq (Llama 3.3 70B)"
    )


@mcp.resource("nexus://config/permissions")
def get_permissions_matrix() -> str:
    """
    Get current declarative tool permissions matrix.
    """
    from backend.app.services.tools.tool_gateway import tool_gateway

    return str(tool_gateway.permissions_config)


@mcp.resource("nexus://system/capabilities")
def get_advanced_capabilities() -> str:
    """
    Declare what this server actually supports.

    Protocol primitives are reported as unsupported unless they are genuinely
    exercised, because a client that reads ``supported: true`` here will build
    on it:

    * ``protocol_elicitations`` / ``roots`` / ``sampling`` -- all client-owned
      in MCP, and none of them initiated by this server.
    * ``human_input_bridge`` -- our own out-of-band mechanism, named for what
      it is rather than borrowing the protocol's name.

    A capabilities endpoint that overclaims is worse than one that admits a
    limit: the failure surfaces in someone else's client, not in ours.
    """
    return json.dumps(
        {
            # Same source as the FastMCP handshake identity above, so the two can
            # no longer disagree about what this server is called.
            "server": settings.MCP_SERVER_NAME,
            "version": settings.MCP_SERVER_VERSION,
            "capabilities": {
                "tools": True,
                "resources": True,
                "prompts": True,
                # MCP elicitation is a PROTOCOL capability: the server calls
                # ctx.elicit() on the client mid-tool-call. This server does no
                # such thing -- FastMCP 4 removed ctx.elicit() from the server API
                # this app targets. `request_user_input` parks the question in our
                # own table and returns immediately; the answer arrives out-of-band
                # on a REST endpoint. Reporting protocol elicitations here would be
                # a client-visible claim about a capability we do not have, so the
                # key is named for what it actually is.
                "human_input_bridge": {
                    "supported": True,
                    "description": "Structured human-input requests parked server-side; "
                    "answers are accepted only from the owning user via the "
                    "authenticated REST endpoint POST /api/v1/tools/elicitations/{id}/respond.",
                },
                # Roots are CLIENT-declared in MCP: the client advertises which
                # filesystem roots it exposes, and the server may read within them.
                # A server cannot declare roots -- there is nothing for a client to
                # act on. These are the data sources this server reads FROM, which is
                # the opposite direction, so it is reported as a resource inventory.
                "server_resources": {
                    "reads_from": [
                        {"uri": "database://conversations", "description": "Conversation/usage telemetry tables"},
                        {"uri": "qdrant://nexus_knowledge", "description": "Embedded document corpus"},
                        {
                            "uri": "e2b://sandbox",
                            "description": "Ephemeral code-execution microVMs (no filesystem persistence)",
                        },
                    ],
                    "description": "Backing data sources this server reads from. Not MCP roots: "
                    "roots are declared by the client and constrain what the server may read.",
                },
                "sampling": {
                    "supported": False,
                    "description": "Sampling is a client-owned primitive; this server never delegates generation to a host LLM.",
                },
                "protocol_elicitations": {
                    "supported": False,
                    "description": "MCP protocol elicitations are not used; see human_input_bridge.",
                },
                "roots": {
                    "supported": False,
                    "description": "Roots are a client-owned primitive; this server declares none.",
                },
            },
        },
        indent=2,
    )


@mcp.tool()
async def request_user_input(conversation_id: str, message: str, schema_json: str, title: str = "Action needed") -> str:
    """
    Park a structured human-input request (MCP elicitation) against a
    conversation. The user answers through the authenticated REST endpoint;
    this tool returns the pending elicitation id (single-use, expiry-bounded).
    """
    from uuid import UUID

    from backend.app.domain.conversation.repository import ConversationRepository
    from backend.app.infrastructure.database.session import async_session_factory
    from backend.app.services.tools.elicitations import ElicitationService

    try:
        schema = json.loads(schema_json)
        convo_uuid = UUID(conversation_id)
    except Exception as exc:
        return f"Error: schema_json must be valid JSON and conversation_id a UUID — {exc}"

    # The owning conversation is resolved from the authenticated identity, never
    # from the argument, and the shared x-nexus-mcp-key credential carries no
    # user identity at all -- so this tool refuses it rather than parking an
    # elicitation against an arbitrary conversation (finding #12).
    caller_id = _authenticated_user_id()
    if caller_id is None:
        return (
            "Error: request_user_input requires an authenticated user; the "
            "shared MCP key has no identity and may not choose a conversation"
        )
    async with async_session_factory() as session:
        owned = await ConversationRepository(session).get_by_id(convo_uuid, user_id=caller_id)
        if owned is None:
            return "Error: conversation not found for the authenticated user"
        service = ElicitationService(session)
        parked = await service.park_elicitation(
            conversation_id=convo_uuid,
            schema=schema,
            message=message,
            title=title,
        )
    return (
        f"Elicitation parked (id: {parked['elicitation_id']}). "
        "The human answers via POST /api/v1/tools/elicitations/{id}/respond "
        "using their own authenticated session; the request expires "
        "automatically if unanswered."
    )


@mcp.tool()
async def create_artifact(
    user_id: str,
    title: str,
    content: str,
    language: str = "markdown",
    conversation_id: str | None = None,
    message_id: str | None = None,
) -> str:
    """
    Persist an AI-generated artifact (document/spec/code) for a user.
    Creates a versioned artifact row — later revisions keep prior content.
    """
    from uuid import UUID

    from backend.app.domain.artifact.schemas import ArtifactCreate
    from backend.app.domain.conversation.repository import ConversationRepository
    from backend.app.infrastructure.database.session import async_session_factory
    from backend.app.services.artifacts.service import ArtifactService

    # The owning user is ALWAYS the authenticated caller. A caller-supplied
    # `user_id` is never trusted: an authenticated MCP client that passed a
    # foreign id could otherwise write artifacts as any user (IDOR). The shared
    # x-nexus-mcp-key credential carries no user identity at all, so this tool
    # refuses it rather than letting it *choose* an owner (finding #12).
    caller_id = _authenticated_user_id()
    if caller_id is None:
        return (
            "Error: create_artifact requires an authenticated user; the shared "
            "MCP key has no identity and may not choose an owner"
        )
    if user_id and str(user_id).strip() and str(user_id).strip() != str(caller_id):
        return "Error: user_id must match the authenticated user"
    user_uuid = caller_id
    if not content.strip():
        return "Error: content must not be empty"
    if len(content) > 200_000:
        return "Error: content exceeds the 200_000 character limit"

    try:
        conversation_uuid = UUID(conversation_id) if conversation_id else None
        message_uuid = UUID(message_id) if message_id else None
    except Exception as exc:
        return f"Error: conversation_id and message_id must be UUIDs — {exc}"

    payload = ArtifactCreate(
        title=title,
        language=language,
        content=content,
        conversation_id=conversation_uuid,
        message_id=message_uuid,
    )
    async with async_session_factory() as session:
        if conversation_uuid is not None:
            owned = await ConversationRepository(session).get_by_id(conversation_uuid, user_id=caller_id)
            if owned is None:
                return "Error: conversation not found for the authenticated user"
        artifact = await ArtifactService(session).create(user_uuid, payload)
    return (
        f"Artifact persisted (id: {artifact.id}, title: {artifact.title!r}, "
        f"version: {artifact.version}, language: {artifact.language})."
    )


# ==========================================
# 3. FastMCP Prompts
# ==========================================
@mcp.prompt()
def code_review_prompt(code: str, language: str = "python") -> str:
    """
    Prompt template for thorough code review and security audit.
    """
    return (
        f"Perform a senior-level code review of the {language} code below. "
        "Evaluate correctness, security, edge cases, and performance. "
        "Report each finding with its severity and a concrete fix, then give an "
        "overall verdict and an improved version of the code.\n\n"
        f"```{language}\n{code}\n```"
    )


@mcp.prompt()
def research_brief_prompt(topic: str) -> str:
    """
    Prompt template for synthesizing deep research briefs.
    """
    return (
        f"Produce a comprehensive, structured research brief on the topic below.\n"
        "Cover an executive summary, key findings, technical impact, open "
        "challenges, and actionable recommendations. Cite verifiable sources and "
        "separate established facts from open questions.\n\n"
        f"Topic: {topic}"
    )
