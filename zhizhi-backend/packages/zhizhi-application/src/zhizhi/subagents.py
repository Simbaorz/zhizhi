"""Bind single-level read-only subagent delegation to Zhizhi's trusted scope and MainAgent record."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

from gewu_agent_runtime.builtins import (
    SubAgentDescriptor,
    SubAgentResult,
    bind_skill_tool,
    build_delegate_agent_tool,
)
from gewu_agent_runtime.builtins.skills import prepare_required_skill, prepare_skill_turn
from gewu_agent_runtime.context import ConversationContextBuilder
from gewu_agent_runtime.context_tokens import DEFAULT_CONTEXT_HARD_LIMIT_PERCENT
from gewu_agent_runtime.domain import AgentRun
from gewu_agent_runtime.llm import Message
from gewu_agent_runtime.subagents import SubAgentBindings, SubAgentExecutor
from gewu_agent_runtime.tools import Tool, ToolContext
from gewu_core.concurrency import finish_before_cancelling
from zhizhi.capabilities import build_read_only_tool_set, build_read_only_workspace
from zhizhi.contracts import AgentContext
from zhizhi.provider import ResolvedTurnCapabilities
from zhizhi.scope import AgentScope
from zhizhi_platform.agents.domain import AgentDefinition, ManagedAgentRecord


class SubagentCapabilityResolver(Protocol):
    async def resolve(
        self,
        scope: AgentScope,
        *,
        agent: AgentDefinition | None = None,
        record: ManagedAgentRecord | None = None,
        context: AgentContext | None = None,
    ) -> ResolvedTurnCapabilities: ...


def delegate_tool(
    resolver: SubagentCapabilityResolver,
    scope: AgentScope,
    record: ManagedAgentRecord,
    executor: SubAgentExecutor,
    *,
    subagents: tuple[AgentDefinition, ...] | None = None,
    context: AgentContext | None = None,
) -> Tool:
    candidates = record.subagent_definitions() if subagents is None else subagents
    children = {child.agent_key: child for child in candidates if child.enabled}

    async def execute(agent_key: str, task: str, parent: ToolContext) -> SubAgentResult:
        child = children[agent_key]

        @asynccontextmanager
        async def prepare(run: AgentRun) -> AsyncIterator[SubAgentBindings]:
            child_context = (
                context.model_copy(update={"slash_target": None})
                if context is not None and context.slash_target is not None
                else context
            )
            resolved = await resolver.resolve(
                scope, agent=child, record=record, context=child_context
            )
            try:
                workspace = build_read_only_workspace(resolved.workspace_backends)
                tool_context = resolved.tool_runtime.create_context(
                    conversation_id=run.conversation_id,
                    run_id=run.run_id,
                    workspace=workspace,
                )
                tools = build_read_only_tool_set(
                    business_data=resolved.business_data_tool,
                    ask_timeout_seconds=resolved.ask_timeout_seconds,
                    mcp_tools=resolved.mcp_tools,
                    allowed_tool_names=resolved.allowed_tool_names,
                )
                messages = [Message.system(resolved.prompt.full)]
                skill_state: dict[str, Any] = {}
                if resolved.required_skill is not None:
                    required_prep = prepare_required_skill(
                        resolved.required_skill,
                        tool_context=tool_context,
                        persisted_state=skill_state,
                    )
                    skill_state = dict(required_prep.state)
                    messages.extend(
                        Message.model_validate(item) for item in required_prep.messages
                    )
                skill_enabled = (
                    resolved.allowed_tool_names is None
                    or "skill" in resolved.allowed_tool_names
                )
                if skill_enabled:
                    preparation = await prepare_skill_turn(
                        metadata={},
                        invocation_target=None,
                        tool_context=tool_context,
                        skill_catalog=resolved.skill_catalog,
                        scene_catalog=resolved.scene_catalog,
                        persisted_state=skill_state,
                        run_id=run.run_id,
                    )
                    tools = bind_skill_tool(tools, preparation.registry)
                    messages.extend(Message.model_validate(item) for item in preparation.messages)
                messages.append(Message.user(task))
                yield SubAgentBindings(
                    model=resolved.model,
                    tools=tools,
                    context=tool_context,
                    messages=tuple(ConversationContextBuilder.normalize(messages)),
                    model_request_context=resolved.model_request_context,
                    max_iterations=resolved.max_iterations,
                    context_hard_limit_percent=(
                        resolved.compaction_policy.hard_limit_percent
                        if resolved.compaction_policy is not None
                        else DEFAULT_CONTEXT_HARD_LIMIT_PERCENT
                    ),
                )
            finally:
                if resolved.model_request_context is not None:
                    await finish_before_cancelling(resolved.model_request_context.aclose())

        return await executor.execute(
            prepare,
            parent=parent,
            task=task,
            agent=SubAgentDescriptor(
                key=child.agent_key, name=child.name, description=child.description
            ),
            timeout_seconds=child.timeout_seconds,
        )

    return build_delegate_agent_tool(
        agents=tuple(
            SubAgentDescriptor(key=child.agent_key, name=child.name, description=child.description)
            for child in children.values()
        ),
        delegate=execute,
        max_delegations=record.config.max_delegations,
    )
