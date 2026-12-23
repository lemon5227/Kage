"""Browser chain inside the existing isolated EvolutionRunner worker."""
import asyncio
from dataclasses import asdict
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import time

from core.evolution.frozen.agentic_loop import AgenticLoop,LoopResult
from core.computer_use.browser import BrowserAdapter
from core.computer_use.skills import BrowserSkillCatalog,BrowserPrimitiveQuota
from core.computer_use.task_environment import browser_task_server,checkpoint,atomic_json,unconfirmed_checkpoint
from core.evolution.agent_provider import KageChainProvider,ExperimentIdentityStore,HistorySession,run_sync
from core.evolution.frozen.prompt_builder import PromptBuilder
from core.tool_executor import ToolExecutor,ToolResult
from core.tool_registry import ToolRegistry
from core.model_provider import ModelProvider,ModelCallLimitExceeded
from core.evolution.runner import Evaluator

BROWSER_SOUL='''You are Kage, completing a browser task through the provided tools.
The runtime supplies an initial DOM observation. Use only current observation_id and target_ref.
Every browser action returns a fresh observation: reuse it for the next action or to confirm the result.
If stale, use the fresh observation returned with the error. Observe or wait when asynchronous results are not yet visible.
Compact-v1 omits false checked; compact-v2 shows checkbox/radio checked true/false. Both omit false disabled and null target properties. Keep checkbox state in mind before clicking.
Confirm the saved result from the page. Tool success and final text alone do not prove completion.
Only use the provided browser tools. No selectors, JavaScript, file writes or invented node references.
'''


def descendant_pids(root):
    rows=[list(map(int,line.split())) for line in subprocess.check_output(['ps','-axo','pid=,ppid='],text=True).splitlines()]
    found={root}
    while True:
        added={pid for pid,parent in rows if parent in found}-found
        if not added: return sorted(found)
        found.update(added)


class CompletionGate(ModelProvider):
    """Trusted external check; no expected values enter model messages."""
    def __init__(self,model,task,workspace):
        self.model,self.task,self.workspace=model,task,workspace
        self.completed=False

    def generate(self,**kwargs):
        if Evaluator.score(self.task,self.workspace)>=1:
            self.completed=True
            raise ModelCallLimitExceeded('external task check passed; no further model request')
        return self.model.generate(**kwargs)


SAVE_LABEL=re.compile(r'^\s*(save|apply|submit|confirm)\b',re.I)


class PreSaveChecker:
    """C4 round 2: before a click on a Save/Apply/Submit control, compare every checkbox on the page with the
    request's per-item goals (on / off / unchanged-from-the-first-observation). If any is wrong, the click is not
    dispatched and the student is told which items to fix. At most `max_blocks` refusals per run, so a disagreement
    can never trap the student. Goals come from Clef's per-item extraction (48/48 correct on the frozen eval set)."""
    def __init__(self,goals,adapter,workspace,max_blocks=2):
        self.goals,self.adapter,self.workspace,self.max_blocks=goals,adapter,Path(workspace),max_blocks
        self.initial=None;self.blocks=0

    def _toggles(self):
        current=self.adapter.current or {}
        return {(t.get('label') or t.get('name') or ''):bool(t.get('checked'))
                for t in current.get('targets',[]) if t.get('input_type') in {'checkbox','radio'}}

    def review(self,name,arguments):
        toggles=self._toggles()
        if self.initial is None and toggles:
            self.initial=dict(toggles)
        if name!='browser_act' or (arguments or {}).get('operation')!='click' or self.blocks>=self.max_blocks:
            return None
        target=next((t for t in (self.adapter.current or {}).get('targets',[])
                     if t.get('target_ref')==arguments.get('target_ref')),None)
        text=(target or {}).get('label') or (target or {}).get('text') or (target or {}).get('name') or ''
        if not target or not SAVE_LABEL.match(str(text)):
            return None
        wrong=[]
        for label,goal in self.goals.items():
            if label not in toggles:continue
            want=(self.initial or {}).get(label,toggles[label]) if goal=='unchanged' else goal=='on'
            if toggles[label]!=want:
                wrong.append(f"{label} is {'on' if toggles[label] else 'off'} but should be {'on' if want else 'off'}")
        entry={'target':text,'wrong':wrong,'blocked':bool(wrong)}
        with (self.workspace/'checker.jsonl').open('a') as stream:
            stream.write(json.dumps(entry,ensure_ascii=False)+'\n')
        if not wrong:return None
        self.blocks+=1
        message=('Checker: not saved yet. Before "'+str(text)+'", fix these items: '+'; '.join(wrong)
                 +'. Then click "'+str(text)+'" again.')
        return ToolResult(name,False,json.dumps({'success':False,'error':'CheckerRejected','message':message,
                          'outcome':'rejected','action_applied':False},ensure_ascii=False),
                          error_type='CheckerRejected',error_message=message,outcome='rejected')


class CheckpointExecutor(ToolExecutor):
    def __init__(self,registry,workspace,page,url,*,settle_saves=False):
        super().__init__(registry,str(workspace))
        self.workspace,self.page,self.url=workspace,page,url
        self.actor="student"
        self.entries=[]
        self.settle_saves=settle_saves
        self.pending_saves=[]
        self.saves_finished=asyncio.Event()
        self.saves_finished.set()
        if settle_saves:
            page.on('request',self._capture_save)
            page.on('requestfinished',self._complete_save)
            page.on('requestfailed',self._complete_save)

    def _capture_save(self,request):
        if request.method=='POST' and request.url==self.url+'/save':
            unconfirmed_checkpoint(self.workspace)
            self.pending_saves.append(request)
            self.saves_finished.clear()

    def _complete_save(self,request):
        if request in self.pending_saves:
            self.pending_saves.remove(request)
            if not self.pending_saves:
                self.saves_finished.set()

    async def checkpoint(self):
        if not self.settle_saves:
            return await checkpoint(self.page,self.url,self.workspace)
        deadline=time.monotonic()+1
        pending=bool(self.pending_saves)
        def unconfirmed(error):
            with (self.workspace/'checkpoint-errors.jsonl').open('a') as stream:
                stream.write(json.dumps({'actor':self.actor,'phase':'save_settle','error':error})+'\n')
            return unconfirmed_checkpoint(self.workspace)
        try:
            if pending: await asyncio.wait_for(self.saves_finished.wait(),timeout=max(.001,deadline-time.monotonic()))
            while deadline-time.monotonic()>.01:
                checked=await asyncio.wait_for(checkpoint(self.page,self.url,self.workspace),timeout=deadline-time.monotonic())
                if checked['readback_matches_backend'] or (not pending and checked['record'] is None): return checked
                await asyncio.sleep(min(.02,max(0,deadline-time.monotonic())))
        except Exception as exc:
            return unconfirmed(f'{type(exc).__name__}: {exc}')
        return unconfirmed('SaveReadbackTimeout: one-second settlement window exhausted')

    async def execute(self,name,arguments,require_confirmation=None):
        checker=getattr(self,'checker',None)
        blocked=checker.review(name,arguments) if checker is not None else None
        result=blocked or await super().execute(name,arguments,require_confirmation)
        self.entries.append({**asdict(result),"arguments":arguments,"actor":self.actor,
                             **(getattr(self,'skill_context',None) or {})})
        with (self.workspace/"actor-tools.jsonl").open("a") as stream:
            stream.write(json.dumps(self.entries[-1],ensure_ascii=False)+"\n")
        try:
            await self.checkpoint()
        except Exception as exc:
            # Do not mask the real action result; preserve evidence-check errors.
            with (self.workspace/'checkpoint-errors.jsonl').open('a') as stream:
                stream.write(json.dumps({'tool':name,'error':f'{type(exc).__name__}: {exc}'})+'\n')
        return result


class BrowserChainProvider(KageChainProvider):
    primary_actor = 'student'
    RESERVATION_INPUT_CAP=48_000
    RESERVATION_OUTPUT_CAP=2_000

    def __init__(self,model_provider,task_def,*,external_completion=False,browser_skill_bundle=None,observation_format='compact-v1',max_loop_steps=None,settle_saves=None,pack_context=False,state_table=False,pack_keep_text=False,checker_goals=None,**kwargs):
        if observation_format not in {'compact-v1', 'compact-v2'}:
            raise ValueError('unsupported browser observation format')
        super().__init__(model_provider,**kwargs)
        # Nominal default remains five. A smaller request guard also bounds the
        # effective loop; explicit experimental budgets must fit that guard.
        if max_loop_steps is None:
            max_loop_steps=min(5,self._model.max_calls)
        if type(max_loop_steps) is not int or not 1<=max_loop_steps<=self._model.max_calls:
            raise ValueError('max_loop_steps must be a positive integer within max_model_calls')
        self.max_loop_steps=max_loop_steps
        self.observation_format=observation_format
        # C4 interface arms (default off, so earlier protocols and cache identities are unchanged):
        # pack_context keeps only the latest full DOM in the student's context (older ones archived),
        # state_table adds page_state (every toggle on/off, every field value) to each observation.
        self.pack_context=bool(pack_context)
        self.state_table=bool(state_table)
        # C4 round 2: archived pages keep their no-longer-shown text; a pre-save checker compares the page's toggles
        # with per-item goals extracted by Clef from the instruction (cached file; scripts/experiments/c4_goals.py).
        self.pack_keep_text=bool(pack_keep_text)
        self.checker_goals_path=checker_goals
        self.checker_goals=None
        if checker_goals:
            self.checker_goals=json.loads(Path(checker_goals).read_text())['goals'].get(task_def['task_id'])
        self.task_def=json.loads(json.dumps(task_def))
        self.external_completion=bool(external_completion)
        # Wait (<=1 s) for a clicked save to reach the page before checking; stream runs use it
        # without the completion gate, so a model that stops right after saving is not a timing coin flip.
        self.settle_saves=self.external_completion if settle_saves is None else bool(settle_saves)
        self.browser_skill_catalog=BrowserSkillCatalog.from_bundle(browser_skill_bundle) if browser_skill_bundle is not None else None

    def _experiment_soul(self):
        soul=BROWSER_SOUL + ('\nSearch available browser skills for a matching workflow, then call by its exact digest and verify the saved result.\n'
                             if self.browser_skill_catalog is not None else '')
        if self.browser_skill_catalog is not None and self.skill_context_mode=='preview':
            preview=[{**item,'description':item['description'][:200]}
                     for item in self.browser_skill_catalog.search('',limit=3)['skills']]
            soul+='\nBrowser reusable skill preview (descriptors only): '+json.dumps(preview,ensure_ascii=False,separators=(',',':'))
            soul+='\nIf a preview matches the goal, invoke skill_call with its digest and required arguments before manual actions; otherwise search.\n'
        if self.state_table:
            soul+='\npage_state in each observation lists every checkbox/radio as on/off and every text field with its current value; compare it with the goal before clicking and before saving.\n'
        if self.extra_guidance:
            soul+='\n'+self.extra_guidance
        return soul

    def _interface(self):
        interface={key:True for key in ('pack_context','state_table','pack_keep_text') if getattr(self,key)}
        if self.checker_goals_path:
            interface['checker_goals']=Path(self.checker_goals_path).name
        return interface

    def cache_identity(self):
        return {**super().cache_identity(),**self._interface(),'browser_task':self.task_def,'external_completion':self.external_completion,
                'observation_format':self.observation_format,'primary_actor':self.primary_actor,
                'max_loop_steps':self._primary_step_limit(),'settle_saves':self.settle_saves,
                'browser_skill_digests':self.browser_skill_catalog.digests if self.browser_skill_catalog is not None else {},
                'browser_skill_interpreter_sha256':hashlib.sha256(Path(__file__).with_name('skills.py').read_bytes()).hexdigest(),
                'adapter_sha256':hashlib.sha256(Path(__file__).with_name('browser.py').read_bytes()).hexdigest(),
                'environment_sha256':hashlib.sha256(Path(__file__).with_name('task_environment.py').read_bytes()).hexdigest()}

    def metadata(self):
        return {**super().metadata(),**self._interface(),'external_completion':self.external_completion,'save_settle_timeout_s':1 if self.settle_saves else 0,
                'observation_format':self.observation_format,'primary_actor':self.primary_actor,
                'max_loop_steps':self._primary_step_limit(),'agentic_loop_max_steps':self._primary_step_limit(),
                'tool_registry':'ToolRegistry(page-scoped browser and workflow tools)' if self.browser_skill_catalog is not None else 'ToolRegistry(page-scoped browser tools only)',
                'browser_skill_digests':self.browser_skill_catalog.digests if self.browser_skill_catalog is not None else {},
                'browser_skill_interpreter_sha256':hashlib.sha256(Path(__file__).with_name('skills.py').read_bytes()).hexdigest(),
                'environment_kind':'resettable-local-http-browser','compact_observations':True,
                'initial_observation':'runtime bootstrap; no simulated model call'}

    def generate_step(self,task_def,step,history,workspace_dir):
        if task_def.get('task_id')!=self.task_def.get('task_id'):
            raise ValueError('browser fixture/checker task does not match execution task')
        self.calls+=1
        output=run_sync(lambda:self._run(task_def,step,history,Path(workspace_dir)))
        self.call_log.append({'task_id':task_def['task_id'],'step':step})
        return output

    def _student_step_limit(self):
        return self.max_loop_steps

    def _primary_step_limit(self):
        return self._student_step_limit() if self.primary_actor=='student' else self.max_loop_steps

    async def _run_actor(self,task,step,workspace,adapter,registry,executor,model,actor,soul,notice='',*,reset_quota=True,max_steps=None,history=None):
        executor.actor=actor
        if reset_quota and hasattr(executor,'browser_quota'):
            executor.browser_quota.used=0
        builder=PromptBuilder(ExperimentIdentityStore(soul),None,registry,
                              prune_tools=False,memory_cfg={'recall_enabled':False})
        actor_model=self._actor_model(model,actor,workspace)
        gate=CompletionGate(actor_model,self.task_def,workspace) if self.external_completion else None
        # history: earlier turns shown before the task (stream A3 memory: a remembered demonstration).
        loop=self.agentic_loop_cls(gate or actor_model,executor,builder,HistorySession(self._history_messages(task,history or [])))
        loop.MAX_STEPS=max_steps if max_steps is not None else (self._primary_step_limit() if actor==self.primary_actor else 5)
        started=time.monotonic()
        observation=await adapter.observe()
        atomic_json(workspace/(actor+'-initial-observation.json'),observation)
        if actor==self.primary_actor: atomic_json(workspace/'initial-observation.json',observation)
        await executor.checkpoint()
        instruction=task['instruction']+notice+'\nInitial browser observation supplied by runtime:\n'+json.dumps(observation,ensure_ascii=False,separators=(',',':'))
        before=len(model.calls)
        tools_before=len(executor.entries)
        try:
            result=await loop.run(instruction)
        except Exception as exc:
            # Keep the live page and already executed actions for teacher recovery.
            result=LoopResult(final_text='',tool_calls_executed=executor.entries[tools_before:],
                              steps=len(model.calls)-before,stop_reason='call_error')
            atomic_json(workspace/(actor+'-error.json'),{'error':f'{type(exc).__name__}: {exc}'})
        elapsed_ms=(time.monotonic()-started)*1000
        await executor.checkpoint()
        if gate and gate.completed: result.stop_reason='external_check'
        atomic_json(workspace/(actor+'-loop-result.json'),asdict(result))
        if actor==self.primary_actor: atomic_json(workspace/'loop-result.json',asdict(result))
        calls=model.calls[before:]
        usage={'api_calls':len(calls)}
        if all('input_tokens' in c['usage'] and 'output_tokens' in c['usage'] for c in calls):
            usage.update({key:sum(c['usage'][key] for c in calls) for key in ['input_tokens','output_tokens']})
        chain={'task_id':task['task_id'],'runner_step':step,'actor':actor,'chain_steps':result.steps,
               'browser_primitives':executor.browser_quota.used if hasattr(executor,'browser_quota') else None,
               'stop_reason':result.stop_reason,'max_loop_steps':loop.MAX_STEPS,'model_calls':len(calls),'tool_calls':len(result.tool_calls_executed),
               'call_usage':[c['usage'] for c in calls],'model_errors':[c['error'] for c in calls if c['error']],
               'model_elapsed_ms':round(sum(c['elapsed_ms'] for c in calls),3),
               'agent_elapsed_ms':round(elapsed_ms,3),'final_text':result.final_text[:2000],
               'browser_version':adapter.page.context.browser.version}
        return {'usage':usage,'chain':chain,
                'tool_results':[dict(self._normalize_tool_call(tc),actor=actor) for tc in result.tool_calls_executed]}

    async def _after_student(self,task,step,workspace,adapter,registry,executor,student):
        return student

    def _actor_model(self,model,actor,workspace):
        if self.pack_context:
            from core.computer_use.context_pack import BrowserContextProvider
            return BrowserContextProvider(model,workspace,trace_name='student-context-pack.jsonl',keep_text=self.pack_keep_text)
        return model

    async def _run(self,task,step,history,workspace):
        from playwright.async_api import async_playwright
        # Every run starts a fresh backend; drop checks left by an earlier run in this workspace
        # (stream A1 retries reuse it), so they can never be scored as this run's result.
        for name in ('backend.json','browser-check.json','browser-outcome.json'):
            (workspace/name).unlink(missing_ok=True)
        with browser_task_server(self.task_def['fixture'],workspace) as (url,state):
            async with async_playwright() as p:
                browser=await p.chromium.launch(headless=True)
                try:
                    context=await browser.new_context()
                    page=await context.new_page();await page.goto(url,wait_until='domcontentloaded',timeout=10000)
                    atomic_json(workspace/'worker-processes.json',descendant_pids(os.getpid()))
                    adapter=BrowserAdapter(page,trace_path=workspace/'browser.jsonl',compact_observations=True,compact_format=self.observation_format,state_table=self.state_table)
                    quota=BrowserPrimitiveQuota(16)
                    registry=ToolRegistry();adapter.register_tools(registry,quota=quota)
                    executor=CheckpointExecutor(registry,workspace,page,url,settle_saves=self.settle_saves)
                    executor.browser_quota=quota
                    if self.checker_goals:
                        executor.checker=PreSaveChecker(self.checker_goals,adapter,workspace)
                    if self.browser_skill_catalog is not None:
                        self.browser_skill_catalog.register_tools(registry,adapter,executor,workspace,quota)
                    student=await self._run_actor(task,step,workspace,adapter,registry,executor,self._model,self.primary_actor,self._experiment_soul(),history=history)
                    output=await self._after_student(task,step,workspace,adapter,registry,executor,student)
                    await checkpoint(page,url,workspace)
                    screenshot_error=None
                    try:
                        await page.screenshot(path=str(workspace/'final.png'),timeout=5000)
                    except Exception as exc:
                        screenshot_error=f'{type(exc).__name__}: {exc}'
                        (workspace/'screenshot-error.txt').write_text(screenshot_error)
                    output['chain']['screenshot_error']=screenshot_error
                    self.last_chain=output['chain']
                    return {'action':{'name':'finish','reason':f"browser chain stopped: {output['chain']['stop_reason']}"},**output}
                finally:
                    await browser.close()


class BrowserCloudProvider(BrowserChainProvider):
    """One real cloud executor from a reset page; no student phase or takeover."""
    primary_actor = 'cloud_direct'
    RESERVATION_INPUT_CAP = 72_000
    RESERVATION_OUTPUT_CAP = 6_144

    def _actor_model(self,model,actor,workspace):
        from core.computer_use.context_pack import BrowserContextProvider
        return BrowserContextProvider(model,workspace,trace_name='cloud-context-pack.jsonl')
