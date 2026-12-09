"""Code mode: the agent sends one Python snippet that calls the server's own tools as functions.

Every `kompas.<tool>(...)` goes through the registered MCP tool (argument validation, session lock,
stage guard, effect, structured errors), so code mode adds no new CAD path. Only call results,
captured print output and a compact call log return to the model.

NOT a security sandbox: builtins are restricted (no import/open/eval) to stop accidental file or
process access, but Python object introspection can escape. Gated by KOMPAS_ALLOW_CODE=1.
"""
import asyncio
import builtins
import json
import math
import os
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from diagnostics import error_info, tool_result

EXCLUDED = {'run_code', 'code_api', 'execute_python_script', 'screenshot'}
# Listed to the client when code mode is on; every other tool is reachable only as kompas.<tool> in run_code.
CORE = ('status', 'list_documents', 'activate_document', 'open_document', 'create_document', 'save_document',
        'save_current_document', 'close_document', 'get_model_tree', 'get_model_properties', 'validate_document',
        'get_assembly_tree', 'check_interference', 'create_closed_profile', 'extrude', 'cut_extrude',
        'delete_feature', 'change_begin', 'change_end', 'change_abort', 'capture_viewport', 'export_model',
        'run_code', 'code_api')


def toolset():
    """core (default with code mode) or full; without code mode hidden tools would be unreachable."""
    code = os.getenv('KOMPAS_ALLOW_CODE') == '1'
    wanted = os.getenv('KOMPAS_TOOLSET', 'core' if code else 'full').lower()
    if wanted not in ('core', 'full'):
        raise ValueError('KOMPAS_TOOLSET must be core or full')
    return wanted if code else 'full'
SAFE_BUILTINS = ('abs', 'all', 'any', 'bool', 'dict', 'divmod', 'enumerate', 'filter', 'float', 'format',
                 'frozenset', 'int', 'isinstance', 'len', 'list', 'map', 'max', 'min', 'next', 'pow', 'range',
                 'repr', 'reversed', 'round', 'set', 'slice', 'sorted', 'str', 'sum', 'tuple', 'zip',
                 'Exception', 'ValueError', 'RuntimeError', 'KeyError', 'IndexError', 'TypeError',
                 'AssertionError', 'StopIteration', 'ZeroDivisionError', 'True', 'False', 'None')
STDOUT_LIMIT = 16000
PROGRESS = Path(__file__).parent / 'artifacts' / 'code_runs' / 'last_run.json'


class KompasToolError(Exception):
    """Raised inside user code when a tool returns success=false; .result holds the full JSON."""
    def __init__(self, tool, result):
        self.tool, self.result = tool, result
        super().__init__(f"{tool}: {result.get('message') if isinstance(result, dict) else result}")


class BudgetExceeded(Exception):
    pass


def _short(value, limit=300):
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + '…'


def normalize(tool, raw):
    """Tool return value -> plain dict, or KompasToolError for any failure."""
    from mcp.types import CallToolResult
    if isinstance(raw, CallToolResult):
        data = raw.structuredContent
        if data is None:
            texts = [c.text for c in raw.content if getattr(c, 'type', '') == 'text']
            try:
                data = json.loads(texts[0]) if texts else {}
            except json.JSONDecodeError:
                data = {'message': texts[0]}
        if raw.isError or data.get('success') is False:
            raise KompasToolError(tool, data)
        return data
    if isinstance(raw, dict):
        if raw.get('success') is False:
            raise KompasToolError(tool, raw)
        return raw
    return {'success': True, 'non_json_result': type(raw).__name__}


def tool_proxy(call, names, budget_s, log):
    """`kompas.find_faces(surface_type='plane')` -> the registered MCP tool, synchronously.
    State lives in this closure, not on the instance, so snippets see no `_call` attribute."""
    names = frozenset(names); deadline = time.monotonic() + budget_s

    def invoke(name, kwargs):
        if time.monotonic() > deadline:
            raise BudgetExceeded(f'Time budget exhausted before {name}; nothing more was executed')
        start = time.monotonic()
        entry = {'tool': name, 'args': _short(kwargs)}
        try:
            data = normalize(name, call(name, kwargs))
            effect = data.get('effect') if isinstance(data, dict) else None
            entry.update(success=True, **({'verdict': effect['verdict']} if effect else {}))
            return data
        except KompasToolError as exc:
            entry.update(success=False, message=exc.result.get('message') if isinstance(exc.result, dict) else str(exc))
            raise
        except Exception as exc:
            entry.update(success=False, message=str(exc))
            raise
        finally:
            entry['seconds'] = round(time.monotonic() - start, 3)
            log.append(entry)
            _write_progress(log)

    class Kompas:
        __slots__ = ()

        def __getattr__(self, name):
            if name not in names:
                raise AttributeError(f'No tool {name!r} in code mode; use code_api() to list them')
            return lambda **kwargs: invoke(name, kwargs)
    return Kompas()


def _write_progress(log):
    try:
        PROGRESS.parent.mkdir(parents=True, exist_ok=True)
        PROGRESS.write_text(json.dumps({'updated': datetime.now(timezone.utc).isoformat(), 'calls': log},
                                       ensure_ascii=False, indent=1, default=str), encoding='utf-8')
    except Exception:
        pass  # progress mirroring must never fail the CAD run


def execute(code, call, names, budget_s=240):
    """Run user code with `kompas` bound to the tool proxy. Pure function: `call(name, args)` does I/O."""
    if os.getenv('KOMPAS_ALLOW_CODE') != '1':
        raise PermissionError('Code mode is disabled. Set KOMPAS_ALLOW_CODE=1 for the kompas server.')
    budget_s = float(budget_s)
    if not 1 <= budget_s <= 3600:
        raise ValueError('budget_s must be 1..3600')
    log, out = [], []
    size = [0]

    def capture(*args, sep=' ', end='\n'):
        text = sep.join(str(a) for a in args) + end
        if size[0] < STDOUT_LIMIT:
            out.append(text[:STDOUT_LIMIT - size[0]]); size[0] += len(text)

    safe = {name: getattr(builtins, name) for name in SAFE_BUILTINS if hasattr(builtins, name)}
    safe['print'] = capture
    namespace = {'__builtins__': safe, 'kompas': tool_proxy(call, names, budget_s, log),
                 'KompasToolError': KompasToolError, 'math': math, 'json': json}
    started = time.monotonic()
    base = {'calls': log, 'seconds': None}
    try:
        exec(compile(code, '<run_code>', 'exec'), namespace)
        result = namespace.get('result')
        json.dumps(result, allow_nan=False, default=None)  # must be JSON for the model
        outcome = {'success': True, 'result': result}
    except Exception as exc:
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == '<run_code>']
        outcome = {**error_info(exc, 'run_code'), 'line': frames[-1].lineno if frames else None,
                   'failed_tool': exc.tool if isinstance(exc, KompasToolError) else None,
                   'tool_result': exc.result if isinstance(exc, KompasToolError) else None,
                   'suggested_actions': ['Read calls: every listed call before the failure was applied',
                                         'Fix the snippet and continue from the failed step; never replay applied mutations']}
    base['seconds'] = round(time.monotonic() - started, 3)
    stdout = ''.join(out) + ('…[output truncated]' if size[0] > STDOUT_LIMIT else '')
    return {**outcome, 'stdout': stdout, **base}


def signature(tool):
    props = tool.parameters.get('properties', {}); required = set(tool.parameters.get('required', []))
    parts = []
    for name, spec in props.items():
        kind = spec.get('type') or '|'.join(t.get('type', '?') for t in spec.get('anyOf', []))
        parts.append(f'{name}: {kind}' + ('' if name in required else f" = {json.dumps(spec.get('default'), ensure_ascii=False)}"))
    return f"{tool.name}({', '.join(parts)})"


def register(mcp):
    """Register run_code/code_api LAST: they see every tool registered before them. With the core
    toolset the others are unlisted from the client but stay callable from snippets."""
    manager = mcp._tool_manager
    library = {}  # every tool, listed or not; filled below after run_code/code_api exist

    def tools():
        return [t for name, t in library.items() if name not in EXCLUDED]

    @mcp.tool()
    async def run_code(code: str, budget_s: float = 240) -> dict:
        """Code mode: run a Python snippet in which every server tool is a function on
        `kompas`, e.g. faces=kompas.find_faces(surface_type='plane', limit=2000)['faces'].
        Keyword arguments only. Calls go through the normal tools (validation, KOMPAS lock,
        stage guard, effect); a success=false result raises KompasToolError (.result has the
        JSON) and stops the snippet unless caught. Assign the JSON answer to `result`;
        print() is captured (16k). Returns result, stdout and a compact log of every call
        (applied mutations stay applied on failure; continue, do not replay). Available:
        math, json, basic builtins; no import/open/eval. Discover functions with code_api.
        budget_s stops before the next call once exceeded. Requires KOMPAS_ALLOW_CODE=1.
        NOT a security sandbox.
        """
        loop = asyncio.get_running_loop()
        names = [t.name for t in tools()]

        def call(name, args):
            if name not in names:  # second line of defence besides the proxy's own check
                raise PermissionError(f'{name} is not available in code mode')
            # Tool.run validates arguments exactly like a client call, listed or not.
            return asyncio.run_coroutine_threadsafe(library[name].run(args, convert_result=False), loop).result()
        try:
            return tool_result(await asyncio.to_thread(execute, code, call, names, budget_s))
        except Exception as exc:
            return tool_result(error_info(exc, 'run_code'))

    @mcp.tool()
    def code_api(query: str = '', names: list[str] = []) -> dict:
        """Code-mode reference generated from the live tool catalog. Without names: one line
        per function (signature + summary), optionally filtered by query substring. With
        names: full documentation of those functions.
        """
        available = {t.name: t for t in tools()}
        if names:
            unknown = [n for n in names if n not in available]
            if unknown:
                return tool_result({'success': False, 'message': f'Unknown functions: {unknown}'})
            return {'success': True, 'functions': [{'signature': 'kompas.' + signature(available[n]),
                                                    'doc': (available[n].description or '').strip()} for n in names]}
        q = query.lower()
        rows = [f"kompas.{signature(t)} — {(t.description or '').strip().splitlines()[0] if t.description else ''}"
                for t in available.values() if q in t.name.lower() or q in (t.description or '').lower()]
        return {'success': True, 'count': len(rows), 'functions': rows,
                'usage': 'run_code(code="faces = kompas.find_faces(surface_type=\'plane\')[\'faces\']\\nresult = len(faces)")'}

    library.update({t.name: t for t in manager.list_tools()})
    if toolset() == 'core':
        for name in list(library):
            if name not in CORE:
                manager.remove_tool(name)
    return toolset()
