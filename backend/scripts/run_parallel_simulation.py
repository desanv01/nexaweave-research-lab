"""
OASIS 双平台并行模拟预设脚本
同时运行Twitter和Reddit模拟，读取相同的配置文件

功能特性:
- 双平台（Twitter + Reddit）并行模拟
- 完成模拟后不立即关闭环境，进入等待命令模式
- 支持通过IPC接收Interview命令
- 支持单个Agent采访和批量采访
- 支持远程关闭环境命令

使用方式:
    python run_parallel_simulation.py --config simulation_config.json
    python run_parallel_simulation.py --config simulation_config.json --no-wait  # 完成后立即关闭
    python run_parallel_simulation.py --config simulation_config.json --twitter-only
    python run_parallel_simulation.py --config simulation_config.json --reddit-only

日志结构:
    sim_xxx/
    ├── twitter/
    │   └── actions.jsonl    # Twitter 平台动作日志
    ├── reddit/
    │   └── actions.jsonl    # Reddit 平台动作日志
    ├── simulation.log       # 主模拟进程日志
    └── run_state.json       # 运行状态（API 查询用）
"""

import sys
import os

import argparse
import asyncio
import json
import logging
import math
import multiprocessing
import random
import signal
import sqlite3
import time
import warnings
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple


# 全局变量：用于信号处理
_shutdown_event = None
_cleanup_done = False
_cli_environments = []

# 添加 backend 目录到路径
# 脚本固定位于 backend/scripts/ 目录
_scripts_dir = os.path.dirname(os.path.abspath(__file__))
_backend_dir = os.path.abspath(os.path.join(_scripts_dir, '..'))
_project_root = os.path.abspath(os.path.join(_backend_dir, '..'))
sys.path.insert(0, _scripts_dir)
sys.path.insert(0, _backend_dir)
# Prefer an installed execution package; retain trusted legacy source fallback.
sys.path.append(os.path.join(_project_root, "services", "knowledge", "src"))

from native_activity import RoundActivity
from native_seed_posts import (
    INFORMATION_BRIDGE, SEED_BRIDGE_DELAY, apply_delayed_seed_transfer, apply_native_seed_posts,
    delayed_seed_destination, validate_information_bridge_clock, validate_native_seed_plan,
    validate_seed_bridge_horizon)
from simulation_action_trace import (
    ACTION_TYPE_MAP,
    FILTERED_ACTIONS,
    _enrich_action_context,
    _get_comment_info,
    _get_post_info,
    _get_user_name,
    fetch_new_actions_from_db,
    get_agent_names_from_config,
)


from native_dependencies import (ActionTypeNames as ActionType, close_environment,
                                 load_native, setup_legacy_cli)


class MaxTokensWarningFilter(logging.Filter):
    """过滤掉 camel-ai 关于 max_tokens 的警告（我们故意不设置 max_tokens，让模型自行决定）"""
    
    def filter(self, record):
        # 过滤掉包含 max_tokens 警告的日志
        if "max_tokens" in record.getMessage() and "Invalid or missing" in record.getMessage():
            return False
        return True


def disable_oasis_logging():
    """
    禁用 OASIS 库的详细日志输出
    OASIS 的日志太冗余（记录每个 agent 的观察和动作），我们使用自己的 action_logger
    """
    # 禁用 OASIS 的所有日志器
    oasis_loggers = [
        "social.agent",
        "social.twitter", 
        "social.rec",
        "oasis.env",
        "table",
    ]
    
    for logger_name in oasis_loggers:
        logger = logging.getLogger(logger_name)
        logger.setLevel(logging.CRITICAL)  # 只记录严重错误
        logger.handlers.clear()
        logger.propagate = False


def init_logging_for_simulation(simulation_dir: str):
    """
    初始化模拟的日志配置
    
    Args:
        simulation_dir: 模拟目录路径
    """
    # 禁用 OASIS 的详细日志
    disable_oasis_logging()
    
    # 清理旧的 log 目录（如果存在）
    old_log_dir = os.path.join(simulation_dir, "log")
    if os.path.exists(old_log_dir):
        import shutil
        shutil.rmtree(old_log_dir, ignore_errors=True)


from action_logger import SimulationLogManager, PlatformActionLogger

def _load_native_engine():
    if globals().get("_native_loaded", False):
        return
    global ModelFactory, ModelPlatformType, oasis, ActionType, LLMAction
    global ManualAction, generate_twitter_agent_graph, generate_reddit_agent_graph
    global TWITTER_ACTIONS, REDDIT_ACTIONS
    (ModelFactory, ModelPlatformType, oasis, ActionType, LLMAction,
     ManualAction, generate_twitter_agent_graph,
     generate_reddit_agent_graph) = load_native()
    TWITTER_ACTIONS = [ActionType(action.value if hasattr(action, "value") else action)
                       for action in TWITTER_ACTIONS]
    REDDIT_ACTIONS = [ActionType(action.value if hasattr(action, "value") else action)
                      for action in REDDIT_ACTIONS]
    globals()["_native_loaded"] = True


# Twitter可用动作（不包含INTERVIEW，INTERVIEW只能通过ManualAction手动触发）
TWITTER_ACTIONS = [
    ActionType.CREATE_POST,
    ActionType.LIKE_POST,
    ActionType.REPOST,
    ActionType.FOLLOW,
    ActionType.DO_NOTHING,
    ActionType.QUOTE_POST,
]

# Reddit可用动作（不包含INTERVIEW，INTERVIEW只能通过ManualAction手动触发）
REDDIT_ACTIONS = [
    ActionType.LIKE_POST,
    ActionType.DISLIKE_POST,
    ActionType.CREATE_POST,
    ActionType.CREATE_COMMENT,
    ActionType.LIKE_COMMENT,
    ActionType.DISLIKE_COMMENT,
    ActionType.SEARCH_POSTS,
    ActionType.SEARCH_USER,
    ActionType.TREND,
    ActionType.REFRESH,
    ActionType.DO_NOTHING,
    ActionType.FOLLOW,
    ActionType.MUTE,
]


# IPC相关常量
from app.services.simulation_ipc import CommandStatus, IPCResponse, SimulationIPCServer

IPC_COMMANDS_DIR = "ipc_commands"
IPC_RESPONSES_DIR = "ipc_responses"
ENV_STATUS_FILE = "env_status.json"

class CommandType:
    """命令类型常量"""
    INTERVIEW = "interview"
    BATCH_INTERVIEW = "batch_interview"
    CLOSE_ENV = "close_env"


class ParallelIPCHandler:
    """
    双平台IPC命令处理器
    
    管理两个平台的环境，处理Interview命令
    """
    
    def __init__(
        self,
        simulation_dir: str,
        twitter_env=None,
        twitter_agent_graph=None,
        reddit_env=None,
        reddit_agent_graph=None
    ):
        self.simulation_dir = simulation_dir
        self.twitter_env = twitter_env
        self.twitter_agent_graph = twitter_agent_graph
        self.reddit_env = reddit_env
        self.reddit_agent_graph = reddit_agent_graph
        
        self._ipc_server = SimulationIPCServer(simulation_dir)
        self.commands_dir = self._ipc_server.commands_dir
        self.responses_dir = self._ipc_server.responses_dir
        self.status_file = os.path.join(simulation_dir, ENV_STATUS_FILE)
    
    def update_status(self, status: str):
        """更新环境状态"""
        self._ipc_server.update_status(
            status,
            twitter_available=self.twitter_env is not None,
            reddit_available=self.reddit_env is not None,
        )
    
    def poll_command(self) -> Optional[Dict[str, Any]]:
        """轮询获取待处理命令"""
        command = self._ipc_server.poll_commands()
        return command.to_dict() if command is not None else None
    
    def send_response(self, command_id: str, status: str, result: Dict = None, error: str = None):
        """发送响应"""
        self._ipc_server.send_response(IPCResponse(
            command_id=command_id,
            status=CommandStatus(status),
            result=result,
            error=error,
        ))
    
    def _get_env_and_graph(self, platform: str):
        """
        获取指定平台的环境和agent_graph
        
        Args:
            platform: 平台名称 ("twitter" 或 "reddit")
            
        Returns:
            (env, agent_graph, platform_name) 或 (None, None, None)
        """
        if platform == "twitter" and self.twitter_env:
            return self.twitter_env, self.twitter_agent_graph, "twitter"
        elif platform == "reddit" and self.reddit_env:
            return self.reddit_env, self.reddit_agent_graph, "reddit"
        else:
            return None, None, None
    
    async def _interview_single_platform(self, agent_id: int, prompt: str, platform: str) -> Dict[str, Any]:
        """
        在单个平台上执行Interview
        
        Returns:
            包含结果的字典，或包含error的字典
        """
        env, agent_graph, actual_platform = self._get_env_and_graph(platform)
        
        if not env or not agent_graph:
            return {"platform": platform, "error": f"{platform}平台不可用"}
        
        try:
            agent = agent_graph.get_agent(agent_id)
            interview_action = ManualAction(
                action_type=ActionType.INTERVIEW,
                action_args={"prompt": prompt}
            )
            actions = {agent: interview_action}
            self._begin_interviews(actual_platform, [{'agent_id': agent_id, 'prompt': prompt}])
            await env.step(actions)
            
            result = self._get_interview_result(agent_id, actual_platform)
            result["platform"] = actual_platform
            return result
            
        except Exception as e:
            return {"platform": platform, "error": str(e)}
    
    async def handle_interview(self, command_id: str, agent_id: int, prompt: str, platform: str = None) -> bool:
        """
        处理单个Agent采访命令
        
        Args:
            command_id: 命令ID
            agent_id: Agent ID
            prompt: 采访问题
            platform: 指定平台（可选）
                - "twitter": 只采访Twitter平台
                - "reddit": 只采访Reddit平台
                - None/不指定: 同时采访两个平台，返回整合结果
            
        Returns:
            True 表示成功，False 表示失败
        """
        # 如果指定了平台，只采访该平台
        if platform in ("twitter", "reddit"):
            result = await self._interview_single_platform(agent_id, prompt, platform)
            
            if "error" in result:
                self.send_response(command_id, "failed", error=result["error"])
                print(f"  Interview失败: agent_id={agent_id}, platform={platform}, error={result['error']}")
                return False
            else:
                self.send_response(command_id, "completed", result=result)
                print(f"  Interview完成: agent_id={agent_id}, platform={platform}")
                return True
        
        # 未指定平台：同时采访两个平台
        if not self.twitter_env and not self.reddit_env:
            self.send_response(command_id, "failed", error="没有可用的模拟环境")
            return False
        
        results = {
            "agent_id": agent_id,
            "prompt": prompt,
            "platforms": {}
        }
        success_count = 0
        
        # 并行采访两个平台
        tasks = []
        platforms_to_interview = []
        
        if self.twitter_env:
            tasks.append(self._interview_single_platform(agent_id, prompt, "twitter"))
            platforms_to_interview.append("twitter")
        
        if self.reddit_env:
            tasks.append(self._interview_single_platform(agent_id, prompt, "reddit"))
            platforms_to_interview.append("reddit")
        
        # 并行执行
        platform_results = await asyncio.gather(*tasks)
        
        for platform_name, platform_result in zip(platforms_to_interview, platform_results):
            results["platforms"][platform_name] = platform_result
            if "error" not in platform_result:
                success_count += 1
        
        if success_count > 0:
            self.send_response(command_id, "completed", result=results)
            print(f"  Interview完成: agent_id={agent_id}, 成功平台数={success_count}/{len(platforms_to_interview)}")
            return True
        else:
            errors = [f"{p}: {r.get('error', '未知错误')}" for p, r in results["platforms"].items()]
            self.send_response(command_id, "failed", error="; ".join(errors))
            print(f"  Interview失败: agent_id={agent_id}, 所有平台都失败")
            return False
    
    async def handle_batch_interview(self, command_id: str, interviews: List[Dict], platform: str = None) -> bool:
        """
        处理批量采访命令
        
        Args:
            command_id: 命令ID
            interviews: [{"agent_id": int, "prompt": str, "platform": str(optional)}, ...]
            platform: 默认平台（可被每个interview项覆盖）
                - "twitter": 只采访Twitter平台
                - "reddit": 只采访Reddit平台
                - None/不指定: 每个Agent同时采访两个平台
        """
        # 按平台分组
        twitter_interviews = []
        reddit_interviews = []
        both_platforms_interviews = []  # 需要同时采访两个平台的
        
        for interview in interviews:
            item_platform = interview.get("platform", platform)
            if item_platform == "twitter":
                twitter_interviews.append(interview)
            elif item_platform == "reddit":
                reddit_interviews.append(interview)
            else:
                # 未指定平台：两个平台都采访
                both_platforms_interviews.append(interview)
        
        # 把 both_platforms_interviews 拆分到两个平台
        if both_platforms_interviews:
            if self.twitter_env:
                twitter_interviews.extend(both_platforms_interviews)
            if self.reddit_env:
                reddit_interviews.extend(both_platforms_interviews)
        
        results = {}
        
        # 处理Twitter平台的采访
        if twitter_interviews and self.twitter_env:
            try:
                twitter_actions = {}
                for interview in twitter_interviews:
                    agent_id = interview.get("agent_id")
                    prompt = interview.get("prompt", "")
                    try:
                        agent = self.twitter_agent_graph.get_agent(agent_id)
                        twitter_actions[agent] = ManualAction(
                            action_type=ActionType.INTERVIEW,
                            action_args={"prompt": prompt}
                        )
                    except Exception as e:
                        print(f"  警告: 无法获取Twitter Agent {agent_id}: {e}")
                
                if twitter_actions:
                    self._begin_interviews("twitter", twitter_interviews)
                    await self.twitter_env.step(twitter_actions)
                    
                    for interview in twitter_interviews:
                        agent_id = interview.get("agent_id")
                        result = self._get_interview_result(agent_id, "twitter")
                        result["platform"] = "twitter"
                        results[f"twitter_{agent_id}"] = result
            except Exception as e:
                print(f"  Twitter批量Interview失败: {e}")
        
        # 处理Reddit平台的采访
        if reddit_interviews and self.reddit_env:
            try:
                reddit_actions = {}
                for interview in reddit_interviews:
                    agent_id = interview.get("agent_id")
                    prompt = interview.get("prompt", "")
                    try:
                        agent = self.reddit_agent_graph.get_agent(agent_id)
                        reddit_actions[agent] = ManualAction(
                            action_type=ActionType.INTERVIEW,
                            action_args={"prompt": prompt}
                        )
                    except Exception as e:
                        print(f"  警告: 无法获取Reddit Agent {agent_id}: {e}")
                
                if reddit_actions:
                    self._begin_interviews("reddit", reddit_interviews)
                    await self.reddit_env.step(reddit_actions)
                    
                    for interview in reddit_interviews:
                        agent_id = interview.get("agent_id")
                        result = self._get_interview_result(agent_id, "reddit")
                        result["platform"] = "reddit"
                        results[f"reddit_{agent_id}"] = result
            except Exception as e:
                print(f"  Reddit批量Interview失败: {e}")
        
        if results:
            self.send_response(command_id, "completed", result={
                "interviews_count": len(results),
                "results": results
            })
            print(f"  批量Interview完成: {len(results)} 个Agent")
            return True
        else:
            self.send_response(command_id, "failed", error="没有成功的采访")
            return False
    
    def _begin_interviews(self, platform, interviews):
        from native_interview_cursor import InterviewCursor
        InterviewCursor.begin(self, platform, interviews)

    def _get_interview_result(self, agent_id: int, platform: str) -> Dict[str, Any]:
        from native_interview_cursor import InterviewCursor
        return InterviewCursor.result(self, agent_id, platform)
    
    async def process_commands(self) -> bool:
        """
        处理所有待处理命令
        
        Returns:
            True 表示继续运行，False 表示应该退出
        """
        command = self.poll_command()
        if not command:
            return True
        
        command_id = command.get("command_id")
        command_type = command.get("command_type")
        args = command.get("args", {})
        
        print(f"\n收到IPC命令: {command_type}, id={command_id}")
        
        if command_type == CommandType.INTERVIEW:
            await self.handle_interview(
                command_id,
                args.get("agent_id", 0),
                args.get("prompt", ""),
                args.get("platform")
            )
            return True
            
        elif command_type == CommandType.BATCH_INTERVIEW:
            await self.handle_batch_interview(
                command_id,
                args.get("interviews", []),
                args.get("platform")
            )
            return True
            
        elif command_type == CommandType.CLOSE_ENV:
            print("收到关闭环境命令")
            self.send_response(command_id, "completed", result={"message": "环境即将关闭"})
            return False
        
        else:
            self.send_response(command_id, "failed", error=f"未知命令类型: {command_type}")
            return True


def load_config(config_path: str) -> Dict[str, Any]:
    """加载配置文件"""
    with open(config_path, 'r', encoding='utf-8') as f:
        return json.load(f)


def create_model(config: Dict[str, Any], use_boost: bool = False):
    """
    创建LLM模型
    
    支持双 LLM 配置，用于并行模拟时提速：
    - 通用配置：LLM_API_KEY, LLM_BASE_URL, LLM_MODEL_NAME
    - 加速配置（可选）：LLM_BOOST_API_KEY, LLM_BOOST_BASE_URL, LLM_BOOST_MODEL_NAME
    
    此脚本只允许显式配置的本机服务。付费请求必须由受保护的父进程管理。
    
    Args:
        config: 模拟配置字典
        use_boost: 是否使用加速 LLM 配置（如果可用）
    """
    # 检查是否有加速配置
    boost_api_key = os.environ.get("LLM_BOOST_API_KEY", "")
    boost_base_url = os.environ.get("LLM_BOOST_BASE_URL", "")
    boost_model = os.environ.get("LLM_BOOST_MODEL_NAME", "")
    has_boost_config = bool(boost_api_key)
    
    # 根据参数和配置情况选择使用哪个 LLM
    if use_boost and has_boost_config:
        # 使用加速配置
        llm_api_key = boost_api_key
        llm_base_url = boost_base_url
        llm_model = boost_model or os.environ.get("LLM_MODEL_NAME", "")
    else:
        # 使用通用配置
        llm_api_key = os.environ.get("LLM_API_KEY", "")
        llm_base_url = os.environ.get("LLM_BASE_URL", "")
        llm_model = os.environ.get("LLM_MODEL_NAME", "")
    
    # 如果 .env 中没有模型名，则使用 config 作为备用
    if not llm_model:
        llm_model = config.get("llm_model", "gpt-4o-mini")
    
    from app.services.legacy_allowance import legacy_camel_model
    return legacy_camel_model(
        base_url=llm_base_url, model=llm_model,
        api_key=llm_api_key or os.environ.get("OPENAI_API_KEY"),
    )


def get_active_agents_for_round(
    env,
    config: Dict[str, Any],
    current_hour: int,
    round_num: int,
    *, simulated_minutes=None, native_dependencies=None, activity=None
) -> List:
    """根据时间和配置决定本轮激活哪些Agent"""
    time_config = config.get("time_config", {})
    agent_configs = config.get("agent_configs", [])
    
    base_min = time_config.get("agents_per_hour_min", 5)
    base_max = time_config.get("agents_per_hour_max", 20)
    
    peak_hours = time_config.get("peak_hours", [9, 10, 11, 14, 15, 20, 21, 22])
    off_peak_hours = time_config.get("off_peak_hours", [0, 1, 2, 3, 4, 5])
    
    version = config.get("feed_policy_version")
    extended = type(version) is int and version == 1
    if current_hour in peak_hours:
        period = "peak"
        multiplier = time_config.get("peak_activity_multiplier", 1.5)
    elif current_hour in off_peak_hours:
        period = "off_peak"
        multiplier = time_config.get("off_peak_activity_multiplier", 0.3)
    elif extended and current_hour in time_config.get("morning_hours", []):
        period = "morning"
        multiplier = time_config.get("morning_activity_multiplier", 1.0)
    elif extended and current_hour in time_config.get("work_hours", []):
        period = "work"
        multiplier = time_config.get("work_activity_multiplier", 1.0)
    else:
        period = "normal"
        multiplier = 1.0
    
    base_draw = random.uniform(base_min, base_max)
    weighted = base_draw * multiplier
    target_count = int(weighted)
    # The opt-in changes only the quota. Eligibility and probability still apply.
    controls = config.get("execution_controls")
    if (0 < weighted < 1 and isinstance(controls, dict)
            and controls.get("positive_quota_floor") is True):
        target_count = 1
    observations = []
    
    candidates = []
    for cfg in agent_configs:
        agent_id = cfg.get("agent_id", 0)
        active_hours = cfg.get("active_hours", list(range(8, 23)))
        activity_level = cfg.get("activity_level", 0.5)
        eligibility_hour = current_hour
        if native_dependencies is not None:
            eligibility_hour, active_hours, activity_level = native_dependencies.schedule_for(
                cfg, simulated_minutes if simulated_minutes is not None else current_hour * 60,
                current_hour)
        
        draw = random.random() if eligibility_hour in active_hours else None
        if draw is not None and draw < activity_level:
            candidates.append(agent_id)
        if activity is not None:
            observations.append((agent_id, eligibility_hour, active_hours, activity_level, draw))
    
    selected_ids = random.sample(
        candidates, 
        min(target_count, len(candidates))
    ) if candidates else []
    
    active_agents = []
    for agent_id in selected_ids:
        try:
            agent = env.agent_graph.get_agent(agent_id)
            if agent is not None:
                active_agents.append((agent_id, agent))
        except Exception:
            pass
    
    if activity is not None:
        offsets = {item[0]: item[1] for item in getattr(
            getattr(native_dependencies, "_controls", None), "activity", ())}
        active_ids = {item[0] for item in active_agents}
        for actor, local, hours, probability, draw in observations:
            if draw is None:
                outcome, reason = "ineligible", "outside_hours"
            elif draw >= probability:
                outcome, reason = "unselected", "probability"
            elif actor not in selected_ids:
                outcome, reason = "unselected", "sample"
            elif actor not in active_ids:
                outcome, reason = "failed", "missing_actor"
            else:
                outcome, reason = "selected", "sample"
            activity.emit("selection", outcome, actor, reason=reason, global_hour=current_hour,
                          local_hour=local, active_hours=list(hours), timezone_offset_minutes=offsets.get(actor, 0),
                          activity_probability=str(probability), probability_draw=None if draw is None else str(draw),
                          period=period, multiplier=str(multiplier), base_draw=str(base_draw),
                          target_count=target_count, candidate_count=len(candidates), selected_count=len(active_agents))
    return active_agents


class PlatformSimulation:
    """平台模拟结果容器"""
    def __init__(self):
        self.env = None
        self.agent_graph = None
        self.total_actions = 0


def _validate_seed_delay(config, max_rounds):
    if INFORMATION_BRIDGE in config:
        validate_information_bridge_clock(config, max_rounds)
    if SEED_BRIDGE_DELAY in config or INFORMATION_BRIDGE in config:
        timing = config.get("time_config", {})
        rounds = (timing.get("total_simulation_hours", 72) * 60) // timing.get("minutes_per_round", 30)
        effective = min(rounds, max_rounds) if max_rounds is not None and max_rounds > 0 else rounds
        validate_seed_bridge_horizon(config, effective)


async def step_native_round(platform, result, config, db_path, action_logger,
                            agent_names, round_index, minutes_per_round, cursor,
                            total_actions, logical_rounds, native_dependencies=None):
    """Advance an already-owned environment and project its acknowledged trace."""
    if platform not in ("twitter", "reddit"):
        raise ValueError("invalid native round platform")

    round_num = round_index + 1
    simulated_minutes = round_index * minutes_per_round
    simulated_hour = (simulated_minutes // 60) % 24
    activity = RoundActivity(result.env, platform, round_num, simulated_minutes, agent_names)
    activity.start()
    active_agents = get_active_agents_for_round(
        result.env, config, simulated_hour, round_index,
        simulated_minutes=simulated_minutes, native_dependencies=native_dependencies, activity=activity,
    )
    # Finish the original sample first. A withheld turn changes only the
    # interactive actor list, never incoming transfers or the round boundary.
    exclusion = getattr(native_dependencies, "withheld_turn", None)
    if exclusion is not None:
        active_agents = exclusion.select(platform, round_num, simulated_minutes, active_agents)
    if action_logger:
        action_logger.log_round_start(round_num, simulated_hour)

    round_action_count = 0
    live = getattr(native_dependencies, 'dynamic_bridge', None)
    if 'dynamic_bridge' in config:
        if live is None or action_logger is None or getattr(native_dependencies, 'paired_rounds', None) is None:
            raise ValueError('live propagation requires a coordinated native session')
        with activity.deliveries(action_logger):
            cursor, delivered = await live.before_round(
                platform, result, round_num, cursor, action_logger, agent_names)
        round_action_count += delivered
        total_actions += delivered
    prior_cursor = cursor
    if delayed_seed_destination(config, platform):
        with activity.deliveries(action_logger):
            seed = await apply_delayed_seed_transfer(result.env, config, round_num, cursor, action_logger, agent_names)
        cursor = seed.trace_cursor  # The curated seed record already accounts for this native trace.
        round_action_count = seed.successful_count
        total_actions += round_action_count

    twitter_capture = platform == "twitter" and native_dependencies is not None
    if twitter_capture and hasattr(native_dependencies, "begin_capture_round"):
        native_dependencies.begin_capture_round(result, round_num, active_agents, cursor)

    if not active_agents:
        if live is not None:
            live.after_round(platform, result, round_num, prior_cursor, cursor, action_logger)
        if action_logger:
            action_logger.log_round_end(round_num, round_action_count)
        activity.finish()
        return cursor, total_actions, False

    if "LLMAction" not in globals():
        _load_native_engine()
    actions = {agent: LLMAction() for _, agent in active_agents}
    if hasattr(native_dependencies, "startup_stage") and round_num == 1:
        native_dependencies.startup_stage = "first_action"
    await activity.step(actions, TWITTER_ACTIONS if platform == "twitter" else REDDIT_ACTIONS)
    if INFORMATION_BRIDGE in config:
        from native_seed_posts import record_bridge_feeds
        record_bridge_feeds(result.env, platform, round_num, cursor, action_logger)

    receipt_options = {"receipts": activity.receipts} if activity.native else {}
    if platform == "twitter":
        capture_deadline = None
        if twitter_capture and hasattr(native_dependencies, "check_capture_projection"):
            capture_deadline = native_dependencies.check_capture_projection(result, round_num)
        actual_actions, cursor = fetch_new_actions_from_db(
            db_path, cursor, agent_names, capture_deadline=capture_deadline, **receipt_options,
        )
    else:
        actual_actions, cursor = fetch_new_actions_from_db(db_path, cursor, agent_names, **receipt_options)

    for action_data in actual_actions:
        if action_logger:
            if live is not None or INFORMATION_BRIDGE in config:
                from native_seed_posts import bind_transfer_target
                bind_transfer_target(result.env, action_data)
            action_logger.log_action(
                round_num=round_num,
                agent_id=action_data['agent_id'],
                agent_name=action_data['agent_name'],
                action_type=action_data['action_type'],
                action_args=action_data['action_args'],
                **{key: action_data[key] for key in ("success", "result") if key in action_data},
            )
            total_actions += 1
            round_action_count += 1
    if live is not None:
        live.after_round(platform, result, round_num, prior_cursor, cursor, action_logger)
    if action_logger:
        action_logger.log_round_end(round_num, round_action_count)

    if twitter_capture and hasattr(native_dependencies, "capture_completed_round"):
        capture_options = {}
        if getattr(native_dependencies, "runner_state_enabled", False) is True:
            capture_options["runner_position"] = (
                round_num, logical_rounds, minutes_per_round, simulated_minutes, total_actions,
            )
        await native_dependencies.capture_completed_round(
            result, round_num, cursor, getattr(action_logger, "log_path", None),
            agent_names, **capture_options,
        )
    activity.finish()
    return cursor, total_actions, True


async def run_twitter_simulation(
    config: Dict[str, Any], 
    simulation_dir: str,
    action_logger: Optional[PlatformActionLogger] = None,
    main_logger: Optional[SimulationLogManager] = None,
    max_rounds: Optional[int] = None,
    native_dependencies=None,
) -> PlatformSimulation:
    """运行Twitter模拟
    
    Args:
        config: 模拟配置
        simulation_dir: 模拟目录
        action_logger: 动作日志记录器
        main_logger: 主日志管理器
        max_rounds: 最大模拟轮数（可选，用于截断过长的模拟）
        
    Returns:
        PlatformSimulation: 包含env和agent_graph的结果对象
    """
    validate_native_seed_plan(config)
    _validate_seed_delay(config, max_rounds)
    result = PlatformSimulation()
    _load_native_engine()
    
    def log_info(msg):
        if main_logger:
            main_logger.info(f"[Twitter] {msg}")
        print(f"[Twitter] {msg}")
    
    log_info("初始化...")
    
    # Twitter 使用通用 LLM 配置
    if hasattr(native_dependencies, "startup_stage"):
        native_dependencies.startup_stage = "twitter_model"
    model = (native_dependencies.model_for("twitter") if native_dependencies is not None
             else create_model(config, use_boost=False))
    
    # OASIS Twitter使用CSV格式
    profile_path = os.path.join(simulation_dir, "twitter_profiles.csv")
    if not os.path.exists(profile_path):
        log_info(f"错误: Profile文件不存在: {profile_path}")
        return result
    
    result.agent_graph = await generate_twitter_agent_graph(
        profile_path=profile_path,
        model=model,
        available_actions=TWITTER_ACTIONS,
    )
    
    # 从配置文件获取 Agent 真实名称映射（使用 entity_name 而非默认的 Agent_X）
    agent_names = get_agent_names_from_config(config)
    # 如果配置中没有某个 agent，则使用 OASIS 的默认名称
    for agent_id, agent in result.agent_graph.get_agents():
        if agent_id not in agent_names:
            agent_names[agent_id] = getattr(agent, 'name', f'Agent_{agent_id}')
    
    db_path = os.path.join(simulation_dir, "twitter_simulation.db")
    if os.path.exists(db_path):
        os.remove(db_path)
    
    if hasattr(native_dependencies, "startup_stage"):
        native_dependencies.startup_stage = "twitter_database"
    platform = (native_dependencies.platform_for("twitter", db_path, oasis)
                if native_dependencies is not None else oasis.DefaultPlatformType.TWITTER)
    result.env = oasis.make(
        agent_graph=result.agent_graph,
        platform=platform,
        database_path=db_path,
        semaphore=30,  # 限制最大并发 LLM 请求数，防止 API 过载
    )
    if native_dependencies is not None:
        native_dependencies.adopt("twitter", result)
    else:
        _cli_environments.append(result.env)
    
    if hasattr(native_dependencies, "startup_stage"):
        native_dependencies.startup_stage = "twitter_reset"
    await result.env.reset()
    log_info("环境已启动")
    
    if action_logger:
        action_logger.log_simulation_start(config)
    
    total_actions = 0
    last_rowid = 0  # 跟踪数据库中最后处理的行号（使用 rowid 避免 created_at 格式差异）
    
    # 执行初始事件
    event_config = config.get("event_config", {})
    initial_posts = event_config.get("initial_posts", [])
    
    # 记录 round 0 开始（初始事件阶段）
    if action_logger:
        action_logger.log_round_start(0, 0)  # round 0, simulated_hour 0
    
    setup = RoundActivity(result.env, "twitter", 0, 0, agent_names)
    setup.start()
    initial_action_count = 0
    with setup.deliveries(action_logger):
        if native_dependencies is not None:
            initial_action_count = await native_dependencies.apply_initial_network(
                "twitter", result.env, action_logger, agent_names)
            total_actions += initial_action_count
        if hasattr(native_dependencies, "startup_stage"):
            native_dependencies.startup_stage = "twitter_seed"
        seed_result = await apply_native_seed_posts(
            result.env, config, "twitter", action_logger, agent_names)
    total_actions += seed_result.successful_count
    initial_action_count += seed_result.successful_count
    last_rowid = seed_result.trace_cursor
    if initial_posts:
        log_info(f"已发布 {seed_result.successful_count} 条初始帖子")
    # 记录 round 0 结束
    if action_logger:
        action_logger.log_round_end(0, initial_action_count)
    if native_dependencies is not None:
        last_rowid = native_dependencies.initial_trace_cursor(result.env)
    setup.finish()
    
    # 主模拟循环
    time_config = config.get("time_config", {})
    total_hours = time_config.get("total_simulation_hours", 72)
    minutes_per_round = time_config.get("minutes_per_round", 30)
    logical_rounds = (total_hours * 60) // minutes_per_round
    total_rounds = logical_rounds
    
    # 如果指定了最大轮数，则截断
    if max_rounds is not None and max_rounds > 0:
        original_rounds = total_rounds
        total_rounds = min(total_rounds, max_rounds)
        if total_rounds < original_rounds:
            log_info(f"轮数已截断: {original_rounds} -> {total_rounds} (max_rounds={max_rounds})")
    
    start_time = datetime.now()
    paired_rounds = getattr(native_dependencies, "paired_rounds", None)
    if paired_rounds is not None:
        await paired_rounds.ready(
            "twitter", result, agent_names, db_path, action_logger, last_rowid,
            total_actions, logical_rounds, minutes_per_round, total_rounds,
        )

    for round_num in range(total_rounds):
        # 检查是否收到退出信号
        if _shutdown_event and _shutdown_event.is_set():
            if main_logger:
                main_logger.info(f"收到退出信号，在第 {round_num + 1} 轮停止模拟")
            break

        last_rowid, total_actions, active = await step_native_round(
            "twitter", result, config, db_path, action_logger, agent_names,
            round_num, minutes_per_round, last_rowid, total_actions, logical_rounds,
            native_dependencies,
        )
        if paired_rounds is not None:
            await paired_rounds.after_round("twitter", round_num + 1, last_rowid, total_actions)

        if active and (round_num + 1) % 20 == 0:
            simulated_minutes = round_num * minutes_per_round
            simulated_hour = (simulated_minutes // 60) % 24
            simulated_day = simulated_minutes // (60 * 24) + 1
            progress = (round_num + 1) / total_rounds * 100
            log_info(f"Day {simulated_day}, {simulated_hour:02d}:00 - Round {round_num + 1}/{total_rounds} ({progress:.1f}%)")
    
    # 注意：不关闭环境，保留给Interview使用
    
    if action_logger:
        if hasattr(native_dependencies, "startup_stage"):
            native_dependencies.startup_stage = "twitter_complete"
        action_logger.log_simulation_end(total_rounds, total_actions)
    
    result.total_actions = total_actions
    elapsed = (datetime.now() - start_time).total_seconds()
    log_info(f"模拟循环完成! 耗时: {elapsed:.1f}秒, 总动作: {total_actions}")
    
    return result


async def run_reddit_simulation(
    config: Dict[str, Any], 
    simulation_dir: str,
    action_logger: Optional[PlatformActionLogger] = None,
    main_logger: Optional[SimulationLogManager] = None,
    max_rounds: Optional[int] = None,
    native_dependencies=None,
) -> PlatformSimulation:
    """运行Reddit模拟
    
    Args:
        config: 模拟配置
        simulation_dir: 模拟目录
        action_logger: 动作日志记录器
        main_logger: 主日志管理器
        max_rounds: 最大模拟轮数（可选，用于截断过长的模拟）
        
    Returns:
        PlatformSimulation: 包含env和agent_graph的结果对象
    """
    validate_native_seed_plan(config)
    _validate_seed_delay(config, max_rounds)
    result = PlatformSimulation()
    _load_native_engine()
    
    def log_info(msg):
        if main_logger:
            main_logger.info(f"[Reddit] {msg}")
        print(f"[Reddit] {msg}")
    
    log_info("初始化...")
    
    # Reddit 使用加速 LLM 配置（如果有的话，否则回退到通用配置）
    if hasattr(native_dependencies, "startup_stage"):
        native_dependencies.startup_stage = "reddit_model"
    model = (native_dependencies.model_for("reddit") if native_dependencies is not None
             else create_model(config, use_boost=True))
    
    profile_path = os.path.join(simulation_dir, "reddit_profiles.json")
    if not os.path.exists(profile_path):
        log_info(f"错误: Profile文件不存在: {profile_path}")
        return result
    
    if native_dependencies is not None:
        # Trusted in-process bridge builds native AgentGraph/SocialAgent objects
        # with an honest prompt for absent optional Reddit profile attributes.
        result.agent_graph = native_dependencies.reddit_agent_graph(REDDIT_ACTIONS)
    else:
        result.agent_graph = await generate_reddit_agent_graph(
            profile_path=profile_path,
            model=model,
            available_actions=REDDIT_ACTIONS,
        )
    
    # 从配置文件获取 Agent 真实名称映射（使用 entity_name 而非默认的 Agent_X）
    agent_names = get_agent_names_from_config(config)
    # 如果配置中没有某个 agent，则使用 OASIS 的默认名称
    for agent_id, agent in result.agent_graph.get_agents():
        if agent_id not in agent_names:
            agent_names[agent_id] = getattr(agent, 'name', f'Agent_{agent_id}')
    
    db_path = os.path.join(simulation_dir, "reddit_simulation.db")
    if os.path.exists(db_path):
        os.remove(db_path)
    
    if hasattr(native_dependencies, "startup_stage"):
        native_dependencies.startup_stage = "reddit_database"
    platform = (native_dependencies.platform_for("reddit", db_path, oasis)
                if native_dependencies is not None else oasis.DefaultPlatformType.REDDIT)
    result.env = oasis.make(
        agent_graph=result.agent_graph,
        platform=platform,
        database_path=db_path,
        semaphore=30,  # 限制最大并发 LLM 请求数，防止 API 过载
    )
    if native_dependencies is not None:
        native_dependencies.adopt("reddit", result)
    else:
        _cli_environments.append(result.env)
    
    if hasattr(native_dependencies, "startup_stage"):
        native_dependencies.startup_stage = "reddit_reset"
    await result.env.reset()
    log_info("环境已启动")
    
    if action_logger:
        action_logger.log_simulation_start(config)
    
    total_actions = 0
    last_rowid = 0  # 跟踪数据库中最后处理的行号（使用 rowid 避免 created_at 格式差异）
    
    # 执行初始事件
    event_config = config.get("event_config", {})
    initial_posts = event_config.get("initial_posts", [])
    
    # 记录 round 0 开始（初始事件阶段）
    if action_logger:
        action_logger.log_round_start(0, 0)  # round 0, simulated_hour 0
    
    setup = RoundActivity(result.env, "reddit", 0, 0, agent_names)
    setup.start()
    initial_action_count = 0
    with setup.deliveries(action_logger):
        if native_dependencies is not None:
            initial_action_count = await native_dependencies.apply_initial_network(
                "reddit", result.env, action_logger, agent_names)
            total_actions += initial_action_count
        if hasattr(native_dependencies, "startup_stage"):
            native_dependencies.startup_stage = "reddit_seed"
        seed_result = await apply_native_seed_posts(
            result.env, config, "reddit", action_logger, agent_names)
    total_actions += seed_result.successful_count
    initial_action_count += seed_result.successful_count
    last_rowid = seed_result.trace_cursor
    if initial_posts:
        log_info(f"已发布 {seed_result.successful_count} 条初始帖子")
    # 记录 round 0 结束
    if action_logger:
        action_logger.log_round_end(0, initial_action_count)
    if native_dependencies is not None:
        last_rowid = native_dependencies.initial_trace_cursor(result.env)
    setup.finish()
    
    # 主模拟循环
    time_config = config.get("time_config", {})
    total_hours = time_config.get("total_simulation_hours", 72)
    minutes_per_round = time_config.get("minutes_per_round", 30)
    logical_rounds = (total_hours * 60) // minutes_per_round
    total_rounds = logical_rounds
    
    # 如果指定了最大轮数，则截断
    if max_rounds is not None and max_rounds > 0:
        original_rounds = total_rounds
        total_rounds = min(total_rounds, max_rounds)
        if total_rounds < original_rounds:
            log_info(f"轮数已截断: {original_rounds} -> {total_rounds} (max_rounds={max_rounds})")
    
    start_time = datetime.now()
    paired_rounds = getattr(native_dependencies, "paired_rounds", None)
    if paired_rounds is not None:
        await paired_rounds.ready(
            "reddit", result, agent_names, db_path, action_logger, last_rowid,
            total_actions, logical_rounds, minutes_per_round, total_rounds,
        )

    for round_num in range(total_rounds):
        # 检查是否收到退出信号
        if _shutdown_event and _shutdown_event.is_set():
            if main_logger:
                main_logger.info(f"收到退出信号，在第 {round_num + 1} 轮停止模拟")
            break

        last_rowid, total_actions, active = await step_native_round(
            "reddit", result, config, db_path, action_logger, agent_names,
            round_num, minutes_per_round, last_rowid, total_actions, logical_rounds,
            native_dependencies,
        )
        if paired_rounds is not None:
            await paired_rounds.after_round("reddit", round_num + 1, last_rowid, total_actions)

        if active and (round_num + 1) % 20 == 0:
            simulated_minutes = round_num * minutes_per_round
            simulated_hour = (simulated_minutes // 60) % 24
            simulated_day = simulated_minutes // (60 * 24) + 1
            progress = (round_num + 1) / total_rounds * 100
            log_info(f"Day {simulated_day}, {simulated_hour:02d}:00 - Round {round_num + 1}/{total_rounds} ({progress:.1f}%)")
    
    # 注意：不关闭环境，保留给Interview使用
    
    if action_logger:
        if hasattr(native_dependencies, "startup_stage"):
            native_dependencies.startup_stage = "reddit_complete"
        action_logger.log_simulation_end(total_rounds, total_actions)
    
    result.total_actions = total_actions
    elapsed = (datetime.now() - start_time).total_seconds()
    log_info(f"模拟循环完成! 耗时: {elapsed:.1f}秒, 总动作: {total_actions}")
    
    return result


async def _main_impl():
    setup_legacy_cli(_project_root, _backend_dir, windows_utf8=True)
    logging.getLogger().addFilter(MaxTokensWarningFilter())
    _load_native_engine()
    parser = argparse.ArgumentParser(description='OASIS双平台并行模拟')
    parser.add_argument(
        '--config', 
        type=str, 
        required=True,
        help='配置文件路径 (simulation_config.json)'
    )
    parser.add_argument(
        '--twitter-only',
        action='store_true',
        help='只运行Twitter模拟'
    )
    parser.add_argument(
        '--reddit-only',
        action='store_true',
        help='只运行Reddit模拟'
    )
    parser.add_argument(
        '--max-rounds',
        type=int,
        default=None,
        help='最大模拟轮数（可选，用于截断过长的模拟）'
    )
    parser.add_argument(
        '--no-wait',
        action='store_true',
        default=False,
        help='模拟完成后立即关闭环境，不进入等待命令模式'
    )
    
    args = parser.parse_args()
    
    # 在 main 函数开始时创建 shutdown 事件，确保整个程序都能响应退出信号
    global _shutdown_event
    _shutdown_event = asyncio.Event()
    
    if not os.path.exists(args.config):
        print(f"错误: 配置文件不存在: {args.config}")
        sys.exit(1)
    
    config = load_config(args.config)
    simulation_dir = os.path.dirname(args.config) or "."
    wait_for_commands = not args.no_wait
    
    # 初始化日志配置（禁用 OASIS 日志，清理旧文件）
    init_logging_for_simulation(simulation_dir)
    
    # 创建日志管理器
    log_manager = SimulationLogManager(simulation_dir)
    twitter_logger = log_manager.get_twitter_logger()
    reddit_logger = log_manager.get_reddit_logger()
    
    log_manager.info("=" * 60)
    log_manager.info("OASIS 双平台并行模拟")
    log_manager.info(f"配置文件: {args.config}")
    log_manager.info(f"模拟ID: {config.get('simulation_id', 'unknown')}")
    log_manager.info(f"等待命令模式: {'启用' if wait_for_commands else '禁用'}")
    log_manager.info("=" * 60)
    
    time_config = config.get("time_config", {})
    total_hours = time_config.get('total_simulation_hours', 72)
    minutes_per_round = time_config.get('minutes_per_round', 30)
    config_total_rounds = (total_hours * 60) // minutes_per_round
    
    log_manager.info(f"模拟参数:")
    log_manager.info(f"  - 总模拟时长: {total_hours}小时")
    log_manager.info(f"  - 每轮时间: {minutes_per_round}分钟")
    log_manager.info(f"  - 配置总轮数: {config_total_rounds}")
    if args.max_rounds:
        log_manager.info(f"  - 最大轮数限制: {args.max_rounds}")
        if args.max_rounds < config_total_rounds:
            log_manager.info(f"  - 实际执行轮数: {args.max_rounds} (已截断)")
    log_manager.info(f"  - Agent数量: {len(config.get('agent_configs', []))}")
    
    log_manager.info("日志结构:")
    log_manager.info(f"  - 主日志: simulation.log")
    log_manager.info(f"  - Twitter动作: twitter/actions.jsonl")
    log_manager.info(f"  - Reddit动作: reddit/actions.jsonl")
    log_manager.info("=" * 60)
    
    start_time = datetime.now()
    
    # 存储两个平台的模拟结果
    twitter_result: Optional[PlatformSimulation] = None
    reddit_result: Optional[PlatformSimulation] = None
    
    if args.twitter_only:
        twitter_result = await run_twitter_simulation(config, simulation_dir, twitter_logger, log_manager, args.max_rounds)
    elif args.reddit_only:
        reddit_result = await run_reddit_simulation(config, simulation_dir, reddit_logger, log_manager, args.max_rounds)
    else:
        # 并行运行（每个平台使用独立的日志记录器）
        results = await asyncio.gather(
            run_twitter_simulation(config, simulation_dir, twitter_logger, log_manager, args.max_rounds),
            run_reddit_simulation(config, simulation_dir, reddit_logger, log_manager, args.max_rounds),
        )
        twitter_result, reddit_result = results
    
    total_elapsed = (datetime.now() - start_time).total_seconds()
    log_manager.info("=" * 60)
    log_manager.info(f"模拟循环完成! 总耗时: {total_elapsed:.1f}秒")
    
    # 是否进入等待命令模式
    if wait_for_commands:
        log_manager.info("")
        log_manager.info("=" * 60)
        log_manager.info("进入等待命令模式 - 环境保持运行")
        log_manager.info("支持的命令: interview, batch_interview, close_env")
        log_manager.info("=" * 60)
        
        # 创建IPC处理器
        ipc_handler = ParallelIPCHandler(
            simulation_dir=simulation_dir,
            twitter_env=twitter_result.env if twitter_result else None,
            twitter_agent_graph=twitter_result.agent_graph if twitter_result else None,
            reddit_env=reddit_result.env if reddit_result else None,
            reddit_agent_graph=reddit_result.agent_graph if reddit_result else None
        )
        ipc_handler.update_status("alive")
        
        # 等待命令循环（使用全局 _shutdown_event）
        try:
            while not _shutdown_event.is_set():
                should_continue = await ipc_handler.process_commands()
                if not should_continue:
                    break
                # 使用 wait_for 替代 sleep，这样可以响应 shutdown_event
                try:
                    await asyncio.wait_for(_shutdown_event.wait(), timeout=0.5)
                    break  # 收到退出信号
                except asyncio.TimeoutError:
                    pass  # 超时继续循环
        except KeyboardInterrupt:
            print("\n收到中断信号")
        except asyncio.CancelledError:
            print("\n任务被取消")
        except Exception as e:
            print(f"\n命令处理出错: {e}")
        
        log_manager.info("\n关闭环境...")
        ipc_handler.update_status("stopped")
    
    log_manager.info("=" * 60)
    log_manager.info("模拟和采访已结束，正在关闭环境")
    log_manager.info(f"日志文件:")
    log_manager.info(f"  - {os.path.join(simulation_dir, 'simulation.log')}")
    log_manager.info(f"  - {os.path.join(simulation_dir, 'twitter', 'actions.jsonl')}")
    log_manager.info(f"  - {os.path.join(simulation_dir, 'reddit', 'actions.jsonl')}")
    log_manager.info("=" * 60)


async def main():
    try:
        await _main_impl()
    finally:
        failed = False
        for env in reversed(_cli_environments):
            try:
                await close_environment(env)
            except Exception:
                failed = True
        _cli_environments.clear()
        if failed:
            raise RuntimeError("native environment close failed")


def setup_signal_handlers(loop=None):
    """
    设置信号处理器，确保收到 SIGTERM/SIGINT 时能够正确退出
    
    持久化模拟场景：模拟完成后不退出，等待 interview 命令
    当收到终止信号时，需要：
    1. 通知 asyncio 循环退出等待
    2. 让程序有机会正常清理资源（关闭数据库、环境等）
    3. 然后才退出
    """
    def signal_handler(signum, frame):
        global _cleanup_done
        sig_name = "SIGTERM" if signum == signal.SIGTERM else "SIGINT"
        print(f"\n收到 {sig_name} 信号，正在退出...")
        
        if not _cleanup_done:
            _cleanup_done = True
            # 设置事件通知 asyncio 循环退出（让循环有机会清理资源）
            if _shutdown_event:
                _shutdown_event.set()
        
        # 不要直接 sys.exit()，让 asyncio 循环正常退出并清理资源
        # 如果是重复收到信号，才强制退出
        else:
            print("强制退出...")
            sys.exit(1)
    
    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)


if __name__ == "__main__":
    setup_signal_handlers()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n程序被中断")
    except SystemExit:
        pass
    finally:
        # 清理 multiprocessing 资源跟踪器（防止退出时的警告）
        try:
            from multiprocessing import resource_tracker
            resource_tracker._resource_tracker._stop()
        except Exception:
            pass
        print("模拟进程已退出")
