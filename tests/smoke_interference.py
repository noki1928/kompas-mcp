"""Live regression for real body interference in an assembly and the new-instance notice.

MCP only. Builds its own part/assembly files under artifacts/ and closes only its documents.
Cubes 20 mm: #1 at x=0, #2 at x=10 (volume overlap with #1), #3 at x=30 (face contact with #2),
#4 at x=100 (free).
"""
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'artifacts'/datetime.now().strftime('interference-%Y%m%d-%H%M%S-%f')


async def main():
    OUT.mkdir(parents=True)
    report=[]; owned=set(); initial=None
    params=StdioServerParameters(command=sys.executable,args=[str(ROOT/'server.py')],
                                env={**os.environ,'KOMPAS_ALLOW_SCRIPTS':'0','KOMPAS_TOOLSET':'full'})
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

            async def create(kind):
                r=await call('create_document',kind=kind); owned.add(r['reference']); return r

            try:
                initial=await call('status')
                print('instance_notice:',initial.get('instance_notice'),flush=True)
                cube=await create('part')
                s=await call('sketch3d',rectangles=[[0,0,20,20]])
                await call('extrude',sketch_id=s['sketch_id'],depth=20)
                path=str(OUT/'cube.m3d')
                await call('save_document',path=path)
                await call('close_document',document_reference=cube['reference']); owned.discard(cube['reference'])

                assembly=await create('assembly')
                await call('check_interference',error=True,max_pairs=0)
                for x in (0,10,30,100):
                    await call('add_component',path=path,position=[x,0,0])
                await call('rebuild_model')
                result=await call('check_interference')
                assert result['components']==4,result
                pairs={tuple(sorted((c['a'],c['b']))) for c in result['collisions']}
                assert len(pairs)==1,result
                (a,b),=pairs
                assert a.endswith('#2') or b.endswith('#2'),result  # #1 and #2 overlap by volume
                assert all('#4' not in n for p in pairs for n in p),result
                contacts=await call('check_interference',touch=True)
                assert contacts['collisions']==result['collisions'],contacts
                faces=[t for t in contacts['touching'] if 'surface_contact' in t['types']]
                assert [sorted((t['a'][-2:],t['b'][-2:])) for t in faces]==[['#2','#3']],contacts  # face contact found
                assert result['touching']==0 and result['pairs_checked']==1,result  # contacts only with touch=true
                narrowed=await call('check_interference',match='nothing-matches-this')
                assert narrowed['pairs_checked']==0 and not narrowed['collisions'],narrowed
                await call('save_document',path=str(OUT/'cubes.a3d'))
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
    print('ALL INTERFERENCE CHECKS PASSED',OUT,flush=True)
    (OUT/'passed.json').write_text(json.dumps({'passed':True,'calls':len(report),'tools_tested':sorted({r['tool'] for r in report})}),encoding='utf-8')


if __name__=='__main__':
    asyncio.run(main())
