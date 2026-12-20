"""One-shot nonretryable narrative activity; PG remains the recovery authority."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import timedelta
import re
from uuid import UUID
from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.common import RetryPolicy, WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker
with workflow.unsafe.imports_passed_through():
    from .report_contracts import ReportError, dispatch, workflow_id

ACTIVITY = 'mf-connected-report-v1'


async def _original_workflow(client, queue, name, workflow_key, wire, validate, *, active_run=None):
    """Pin the lookup to the first execution and its one exact dispatch payload."""
    description = await client.get_workflow_handle(workflow_key).describe()
    run_id = description.run_id
    if (description.id != workflow_key or type(run_id) is not str or str(UUID(run_id)) != run_id
            or description.workflow_type != name or description.task_queue != queue
            or active_run is not None and (description.status.name != 'RUNNING' or run_id != active_run)
            or description.status.name not in {'RUNNING', 'COMPLETED', 'FAILED', 'CANCELED',
                                               'TERMINATED', 'TIMED_OUT'}):
        raise ValueError
    handle = client.get_workflow_handle(workflow_key, run_id=run_id)
    first = await anext(handle.fetch_history_events(page_size=1))
    start = first.workflow_execution_started_event_attributes
    if (first.event_id != 1 or not first.HasField('workflow_execution_started_event_attributes')
            or start.first_execution_run_id != run_id or start.original_execution_run_id != run_id
            or start.continued_execution_run_id or start.attempt != 1
            or start.HasField('parent_workflow_execution')
            or getattr(start, 'workflow_id', '') not in ('', workflow_key)
            or start.workflow_type.name != name or start.task_queue.name != queue
            or len(start.input.payloads) != 1):
        raise ValueError
    prior, = await client.data_converter.decode(start.input.payloads)
    if validate(prior) != wire:
        raise ValueError
    return dict(workflow_id=workflow_key, run_id=run_id)


def _verified_generate(owner, name, activity_type, wire, key, validate):
    """Admit one synchronous activity only on the original running workflow."""
    from .report_store import _activity_execution

    wire = dict(validate(wire))
    workflow_key = key(wire)
    info = activity.info()
    loop = owner._loop
    if (loop is None or not loop.is_running() or info.is_local is not False
            or info.namespace != owner.client.namespace or info.activity_type != activity_type
            or type(info.attempt) is not int or info.attempt != 1 or info.task_queue != owner.queue
            or info.workflow_id != workflow_key or info.workflow_type != name
            or type(info.workflow_run_id) is not str or activity.is_cancelled()):
        raise ValueError
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None
    if current_loop is loop:
        raise ValueError
    activity.heartbeat()
    lookup = _original_workflow(owner.client, owner.queue, name, workflow_key, wire, validate,
                                active_run=info.workflow_run_id)
    future = asyncio.run_coroutine_threadsafe(asyncio.wait_for(lookup, timeout=8), loop)
    try:
        ref = future.result(timeout=10)
    except BaseException:
        future.cancel()
        raise
    activity.heartbeat()
    if activity.is_cancelled() or owner.allow() is not True or owner._loop is not loop:
        raise ValueError
    with _activity_execution(wire, ref):
        return owner.host.generate(wire, heartbeat=activity.heartbeat, cancelled=activity.is_cancelled)


@workflow.defn
class ConnectedReportWorkflow:
    @workflow.run
    async def run(self, wire):
        dispatch(wire)
        result = await workflow.execute_activity(ACTIVITY, wire,
            start_to_close_timeout=timedelta(seconds=630), heartbeat_timeout=timedelta(seconds=15),
            retry_policy=RetryPolicy(maximum_attempts=1))
        if (type(result) is not dict or set(result) != {'schema_version', 'report_id', 'plan_sha256', 'state'}
                or type(result['schema_version']) is not int or result['schema_version'] != 1
                or result['report_id'] != wire['report_id'] or result['plan_sha256'] != wire['plan_sha256']
                or result['state'] not in ('completed', 'failed', 'cancelled', 'uncertain')):
            raise ApplicationError('report_uncertain', type='report_uncertain', non_retryable=True)
        return result


class TemporalReportHost:
    def __init__(self, *, client, task_queue, trusted_host, allow_dispatch=None, max_concurrent_activities=1):
        if (not isinstance(client, Client) or type(task_queue) is not str
                or re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,127}', task_queue) is None
                or not callable(getattr(trusted_host, 'generate', None))
                or type(max_concurrent_activities) is not int or not 1 <= max_concurrent_activities <= 4):
            raise ReportError('report_unavailable')
        self.client, self.queue, self.host = client, task_queue, trusted_host
        self.allow, self.concurrency = allow_dispatch, max_concurrent_activities
        self._loop = None

    @activity.defn(name=ACTIVITY)
    def report(self, wire):
        try:
            dispatch(wire)
            if not callable(self.allow) or self.allow() is not True:
                raise ReportError('model_calls_disabled')
            result = _verified_generate(self, 'ConnectedReportWorkflow', ACTIVITY, wire, workflow_id, dispatch)
            return {key: result[key] for key in ('schema_version', 'report_id', 'plan_sha256', 'state')}
        except BaseException:
            # No exception causes, paths, prompts or transport bodies in history.
            raise ApplicationError('report_uncertain', type='report_uncertain', non_retryable=True) from None

    @asynccontextmanager
    async def worker(self):
        if self._loop is not None:
            raise ReportError('report_unavailable')
        pool = ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix='mf-report')
        self._loop = asyncio.get_running_loop()
        try:
            async with Worker(self.client, task_queue=self.queue, workflows=[ConnectedReportWorkflow],
                activities=[self.report], activity_executor=pool, max_concurrent_activities=self.concurrency,
                graceful_shutdown_timeout=timedelta(seconds=20)) as owned:
                yield owned
        finally:
            self._loop = None
            pool.shutdown(wait=True, cancel_futures=True)

    async def schedule(self, wire):
        dispatch(wire)
        if not callable(self.allow) or self.allow() is not True:
            raise ReportError('model_calls_disabled')
        row = self.host.store.get(self.host.principal, wire['report_id'], wire['plan_sha256'])
        if (str(row.attempt_id) != wire['attempt_id'] or row.state != 'queued'
                or row.cancel_requested or row.workflow is not None):
            raise ReportError('conflict')
        try:
            handle = await asyncio.wait_for(self.client.start_workflow(ConnectedReportWorkflow.run, wire,
                id=workflow_id(wire), task_queue=self.queue, id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.FAIL, execution_timeout=timedelta(seconds=650)), 10)
            return dict(workflow_id=handle.id, run_id=handle.first_execution_run_id)
        except Exception:
            raise ReportError('report_uncertain') from None

    async def recover(self, wire):
        dispatch(wire)
        try:
            return await asyncio.wait_for(_original_workflow(self.client, self.queue,
                'ConnectedReportWorkflow', workflow_id(wire), dict(wire), dispatch), 8)
        except Exception:
            raise ReportError('report_uncertain') from None

    def scheduler_for(self, owned_loop):
        """Bridge only to an existing owned loop, no new background loop/thread."""
        if not owned_loop.is_running():
            raise ReportError('report_unavailable')
        def invoke(method, wire):
            if not owned_loop.is_running():
                raise ReportError('report_unavailable')
            try:
                current_loop = asyncio.get_running_loop()
            except RuntimeError:
                current_loop = None
            if current_loop is owned_loop:
                raise ReportError('report_unavailable')
            future = asyncio.run_coroutine_threadsafe(method(dict(wire)), owned_loop)
            try:
                return future.result(timeout=12)
            except Exception:
                future.cancel()
                raise ReportError('report_uncertain') from None
        def schedule(wire):
            return invoke(self.schedule, wire)
        schedule.recover = lambda wire: invoke(self.recover, wire)
        return schedule
