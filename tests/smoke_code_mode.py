"""Live regression for code mode (run_code / code_api).

MCP only, KOMPAS_ALLOW_CODE=1 and scripts disabled. Works in its own new documents and closes only those.
"""
import asyncio
import json
import math
import os
import sys
from datetime import datetime
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'artifacts'/datetime.now().strftime('codemode-%Y%m%d-%H%M%S-%f')

BUILD = """
doc = kompas.create_document(kind='part')
s = kompas.sketch3d(rectangles=[[0, 0, 40, 30]])
boss = kompas.extrude(sketch_id=s['sketch_id'], depth=20)
top = [f for f in kompas.find_faces(surface_type='plane', limit=500)['faces']
       if abs(f['bounds_mm'][2] - 20) < 1e-6 and abs(f['bounds_mm'][5] - 20) < 1e-6]
hole = kompas.create_closed_profile(plane_object_id=top[0]['object_id'], origin=[0, 0, 20],
                                    x_axis=[1, 0, 0], y_axis=[0, 1, 0],
                                    contours=[[{'kind': 'circle', 'center': [20, 15], 'radius': 5}]])
cut = kompas.cut_extrude(sketch_id=hole['sketch_id'], depth=8, direction=[0, 0, -1])
print('verdicts', boss['effect']['verdict'], cut['effect']['verdict'])
result = {'document': doc['reference'], 'volume': kompas.get_model_properties()['volume_mm3'],
          'cut_delta': cut['effect']['volume_delta_mm3']}
"""


async def main():
    OUT.mkdir(parents=True)
    report=[]; owned=set(); initial=None
    params=StdioServerParameters(command=sys.executable,args=[str(ROOT/'server.py')],
                                env={**os.environ,'KOMPAS_ALLOW_SCRIPTS':'0','KOMPAS_ALLOW_CODE':'1'})
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()

            async def call(tool,error=False,**args):
                r=await session.call_tool(tool,args)
                data=r.structuredContent or json.loads(r.content[0].text)
                failure=bool(r.isError) or data.get('success') is False
                report.append({'tool':tool,'arguments':args,'result':data,'expected_error':error,'passed':failure==error})
                (OUT/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
                assert failure==error,(tool,data)
                print('PASS',tool,'expected error' if error else '',flush=True)
                return data

            try:
                listed={t.name for t in (await session.list_tools()).tools}
                assert len(listed)==24 and 'find_faces' not in listed and 'run_code' in listed,sorted(listed)
                initial=await call('status')
                listing=await call('code_api',query='extrude')
                assert any(row.startswith('kompas.extrude(') for row in listing['functions']),listing
                assert not any('run_code' in row.split('(')[0] for row in listing['functions']),listing
                await call('code_api',names=['cut_extrude'])

                built=await call('run_code',code=BUILD)
                owned.add(built['result']['document'])
                expected=40*30*20-math.pi*25*8
                assert math.isclose(built['result']['volume'],expected,rel_tol=1e-6),built
                assert math.isclose(built['result']['cut_delta'],-math.pi*25*8,rel_tol=1e-6),built
                assert built['stdout']=='verdicts ok ok\n',built
                assert [c['tool'] for c in built['calls']][:3]==['create_document','sketch3d','extrude'],built

                # A rejected step stops the snippet; earlier calls are reported as applied.
                failed=await call('run_code',error=True,code=(
                    "kompas.check_model_contract(expected={'body_count': 1})\n"
                    "kompas.check_model_contract(expected={'body_count': 7})\n"
                    "kompas.get_model_properties()"))
                assert failed['failed_tool']=='check_model_contract' and failed['line']==2,failed
                assert [c['success'] for c in failed['calls']]==[True,False],failed

                # Stage + caught error inside one snippet: abort restores the start volume.
                staged=await call('run_code',code=(
                    "kompas.change_begin(label='code mode abort')\n"
                    "s = kompas.sketch3d(rectangles=[[50, 0, 10, 10]])\n"
                    "kompas.extrude(sketch_id=s['sketch_id'], depth=5, result_mode='auto')\n"
                    "try:\n    kompas.delete_feature(name='no such feature')\nexcept KompasToolError as e:\n"
                    "    print('caught', e.tool)\n"
                    "kompas.change_abort()\n"
                    "result = kompas.get_model_properties()['volume_mm3']"))
                assert math.isclose(staged['result'],expected,rel_tol=1e-9),staged
                assert staged['stdout']=='caught delete_feature\n',staged

                await call('run_code',error=True,code="import os")
                await call('run_code',error=True,code="kompas.execute_python_script(code='result=1')")
            finally:
                try:
                    docs=await call('list_documents')
                    for doc in docs['documents']:
                        if doc['reference'] in owned:
                            await call('close_document',document_reference=doc['reference'],discard_changes=True)
                    if initial and initial['active']:
                        await call('activate_document',document_reference=initial['active']['reference'])
                except Exception as exc:
                    (OUT/'cleanup-error.txt').write_text(str(exc),encoding='utf-8')
    print('ALL CODE MODE CHECKS PASSED',OUT,flush=True)
    (OUT/'passed.json').write_text(json.dumps({'passed':True,'calls':len(report),'tools_tested':sorted({r['tool'] for r in report})}),encoding='utf-8')


if __name__=='__main__':
    asyncio.run(main())
