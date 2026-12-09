import asyncio
import json
import unittest
from unittest.mock import patch

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

import code_mode
from code_mode import execute, normalize, KompasToolError
from diagnostics import tool_result

ENABLED = {'KOMPAS_ALLOW_CODE': '1'}


def fake_tools(**responses):
    calls = []

    def call(name, args):
        calls.append((name, args))
        value = responses[name]
        return value(args) if callable(value) else value
    return call, calls


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(code_mode, 'PROGRESS', code_mode.Path(self.id()).with_suffix('.json'))
        self.addCleanup(patcher.stop); patcher.start()
        self.addCleanup(lambda: code_mode.PROGRESS.unlink(missing_ok=True))

    def run_code(self, code, budget_s=60, **responses):
        call, calls = fake_tools(**responses)
        with patch.dict('os.environ', ENABLED):
            return execute(code, call, list(responses), budget_s), calls

    def test_disabled_by_default(self):
        with patch.dict('os.environ', {'KOMPAS_ALLOW_CODE': '0'}):
            with self.assertRaises(PermissionError):
                execute('result=1', lambda n, a: {}, [], 10)

    def test_calls_tools_filters_and_returns_result(self):
        faces = {'success': True, 'faces': [{'area_mm2': a} for a in (5, 50, 500)]}
        r, calls = self.run_code("f = kompas.find_faces(surface_type='plane')['faces']\n"
                                 "print('faces', len(f))\nresult = max(x['area_mm2'] for x in f)",
                                 find_faces=faces)
        self.assertTrue(r['success']); self.assertEqual(r['result'], 500)
        self.assertEqual(r['stdout'], 'faces 3\n')
        self.assertEqual(calls, [('find_faces', {'surface_type': 'plane'})])
        self.assertEqual(r['calls'][0]['tool'], 'find_faces'); self.assertTrue(r['calls'][0]['success'])

    def test_failure_stops_and_reports_applied_calls(self):
        ok = {'success': True, 'name': 'Бобышка', 'effect': {'verdict': 'ok'}}
        bad = CallToolResult(isError=True, structuredContent={'success': False, 'message': 'contract'},
                             content=[TextContent(type='text', text='{}')])
        r, calls = self.run_code("kompas.extrude(sketch_id='a', depth=1)\nkompas.cut_extrude(sketch_id='b', depth=1)\n"
                                 "kompas.extrude(sketch_id='c', depth=1)", extrude=ok, cut_extrude=bad)
        self.assertFalse(r['success']); self.assertEqual(r['line'], 2); self.assertEqual(r['failed_tool'], 'cut_extrude')
        self.assertEqual([c['tool'] for c in r['calls']], ['extrude', 'cut_extrude'])
        self.assertEqual(r['calls'][0]['verdict'], 'ok'); self.assertFalse(r['calls'][1]['success'])
        self.assertEqual(len(calls), 2)  # the third call never ran

    def test_tool_error_can_be_caught(self):
        r, _ = self.run_code("try:\n    kompas.delete_feature(name='x')\nexcept KompasToolError as e:\n"
                             "    result = e.result['message']", delete_feature={'success': False, 'message': 'no such'})
        self.assertTrue(r['success']); self.assertEqual(r['result'], 'no such')

    def test_restricted_builtins(self):
        for code in ('import os', "open('x.txt','w')", "eval('1')", "__import__('os')"):
            r, _ = self.run_code(code)
            self.assertFalse(r['success'], code)

    def test_unknown_and_private_names_rejected(self):
        r, _ = self.run_code('kompas.not_a_tool()', find_faces={})
        self.assertFalse(r['success']); self.assertIn('code_api', r['message'])
        for code in ('kompas._call', 'kompas.__dict__', "kompas.execute_python_script(code='')"):
            r, _ = self.run_code(code, find_faces={})
            self.assertFalse(r['success'], code)

    def test_budget_stops_before_next_call(self):
        import time
        r, calls = self.run_code("kompas.status()\nkompas.status()", budget_s=1,
                                 status=lambda a: (time.sleep(1.1), {'success': True})[1])
        self.assertFalse(r['success']); self.assertEqual(r['error_type'], 'BudgetExceeded')
        self.assertEqual(len(calls), 1)

    def test_result_must_be_json(self):
        r, _ = self.run_code("result = {1, 2}")
        self.assertFalse(r['success'])

    def test_stdout_is_bounded(self):
        r, _ = self.run_code("for i in range(5000): print('x' * 20)")
        self.assertLessEqual(len(r['stdout']), code_mode.STDOUT_LIMIT + 40)
        self.assertTrue(r['stdout'].endswith('[output truncated]'))

    def test_progress_mirrored(self):
        self.run_code("kompas.status()", status={'success': True})
        self.assertEqual(json.loads(code_mode.PROGRESS.read_text(encoding='utf-8'))['calls'][0]['tool'], 'status')


class NormalizeTests(unittest.TestCase):
    def test_shapes(self):
        self.assertEqual(normalize('t', {'success': True, 'x': 1})['x'], 1)
        with self.assertRaises(KompasToolError): normalize('t', {'success': False, 'message': 'm'})
        with self.assertRaises(KompasToolError): normalize('t', tool_result({'success': False, 'message': 'm'}))
        self.assertEqual(normalize('t', object())['non_json_result'], 'object')


class FastMcpBridgeTests(unittest.TestCase):
    """run_code calls registered tools through FastMCP itself (validation included)."""
    def build(self):
        mcp = FastMCP('test')

        @mcp.tool()
        def add(a: int, b: int = 2) -> dict:
            """Add two integers."""
            return {'success': True, 'sum': a + b}

        @mcp.tool()
        def fail() -> dict:
            """Always fails."""
            return tool_result({'success': False, 'message': 'boom'})
        code_mode.register(mcp)
        return mcp

    def call(self, mcp, name, args):
        async def go():
            return await mcp._tool_manager.call_tool(name, args, convert_result=False)
        return asyncio.run(go())

    def test_run_code_round_trip(self):
        mcp = self.build()
        with patch.dict('os.environ', ENABLED), patch.object(code_mode, 'PROGRESS', code_mode.Path('bridge_progress.json')):
            try:
                r = self.call(mcp, 'run_code', {'code': "result = kompas.add(a=3)['sum'] + kompas.add(a=1, b=1)['sum']"})
                self.assertEqual(r['result'], 7)
                r = self.call(mcp, 'run_code', {'code': "kompas.add(a='not a number')"})
                self.assertTrue(r.isError)
                r = self.call(mcp, 'run_code', {'code': "kompas.fail()"})
                self.assertEqual(r.structuredContent['failed_tool'], 'fail')
                r = self.call(mcp, 'run_code', {'code': "kompas.run_code(code='')"})
                self.assertTrue(r.isError)  # code mode cannot recurse into itself
            finally:
                code_mode.Path('bridge_progress.json').unlink(missing_ok=True)

    def test_core_toolset_hides_others_but_code_reaches_them(self):
        with patch.dict('os.environ', ENABLED), patch.object(code_mode, 'CORE', ('add', 'run_code', 'code_api')), \
             patch.object(code_mode, 'PROGRESS', code_mode.Path('core_progress.json')):
            try:
                mcp = self.build()
                listed = {t.name for t in asyncio.run(mcp.list_tools())}
                self.assertEqual(listed, {'add', 'run_code', 'code_api'})
                r = self.call(mcp, 'run_code', {'code': "kompas.fail()"})  # unlisted, still callable
                self.assertEqual(r.structuredContent['failed_tool'], 'fail')
                self.assertEqual(self.call(mcp, 'code_api', {})['count'], 2)
            finally:
                code_mode.Path('core_progress.json').unlink(missing_ok=True)

    def test_toolset_selection(self):
        cases = [({'KOMPAS_ALLOW_CODE': '1'}, 'core'), ({'KOMPAS_ALLOW_CODE': '1', 'KOMPAS_TOOLSET': 'full'}, 'full'),
                 ({'KOMPAS_ALLOW_CODE': '0', 'KOMPAS_TOOLSET': 'core'}, 'full')]  # hidden tools need code mode
        for env, expected in cases:
            with patch.dict('os.environ', env, clear=True):
                self.assertEqual(code_mode.toolset(), expected, env)
        with patch.dict('os.environ', {'KOMPAS_ALLOW_CODE': '1', 'KOMPAS_TOOLSET': 'all'}):
            with self.assertRaises(ValueError): code_mode.toolset()

    def test_real_core_names_exist(self):
        import server
        names = set(code_mode.CORE)
        everything = {t.name for t in server.mcp._tool_manager.list_tools()} | {'run_code', 'code_api'}
        self.assertFalse(names - everything, names - everything)
        self.assertEqual(len(code_mode.CORE), 24)

    def test_code_api_lists_and_documents(self):
        mcp = self.build()
        listing = self.call(mcp, 'code_api', {})
        self.assertEqual(listing['count'], 2)
        self.assertTrue(any(row.startswith('kompas.add(a: integer, b: integer = 2)') for row in listing['functions']))
        doc = self.call(mcp, 'code_api', {'names': ['add']})
        self.assertIn('Add two integers', doc['functions'][0]['doc'])
        self.assertTrue(self.call(mcp, 'code_api', {'names': ['run_code']}).isError)


if __name__ == '__main__':
    unittest.main()
