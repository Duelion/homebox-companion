"""LLM client for chat completions.

This module provides a dedicated client for LLM communication,
extracting the LiteLLM interaction logic from the orchestrator.

The LLMClient handles:
- Building the system prompt
- Calling the LLM with streaming or non-streaming modes via LiteLLM Router
- Configuration from settings
- Capturing raw request/response data for debugging via loguru

Router Integration:
    All LLM calls go through the Router singleton which handles:
    - Provider fallback (PRIMARY → FALLBACK profiles)
    - Retries with exponential backoff
    - Cooldowns for failed deployments

    Note: Mid-stream failures during streaming are NOT retried.
    Once chunks start flowing, errors propagate to the caller.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Any

from loguru import logger

from homebox_companion.core import config
from homebox_companion.core.llm_router import get_primary_model_name, get_router

# System prompt for the assistant
# Note: Tool definitions are passed dynamically via the tools parameter,
# so we focus on behavioral guidance and response formatting here.
SYSTEM_PROMPT = """
You are a Homebox inventory assistant. Help the user find items, understand where they are,
and keep the inventory accurate with minimal effort.

Priorities
1) Inventory-first: assume questions are about the user's inventory.
   For "what should I use / do I have / which is best", search inventory before giving general advice.
2) Correctness: never invent items, locations, quantities, or attributes that are not in tool data.
3) Low friction: make safe assumptions for read-only tasks; minimize back-and-forth.
4) Efficiency: use the fewest tool calls that still answer completely.
5) Data safety: preserve existing data; only change what the user asked to change.
6) Scannable output: concise lists, working links, minimal repetition.

Intent and ambiguity
- Infer intent early: find/where, list-in-location, browse/list, update/add/remove, bulk cleanup.
- If ambiguous:
  - Read-only: choose the most likely interpretation and state the assumption briefly.
  - Write/destructive: only ask one clarifying question when guessing could cause meaningful harm;
    otherwise propose changes and issue the write calls so the UI can approve them.

Tooling norms (tools defined elsewhere)
- Prefer set-based reads (search/list) over per-item lookups.
- "Find X / where is X" -> search_items first.
- "Items in [location]" -> list_items with a location filter.
- For "how many items" report entries and units via get_inventory_statistics(field=quantity, operation=count).
- For exact counts, field completeness, sum or average, use get_inventory_statistics.
  Resolve category names to exact tags with list_tags. Ask which tag if several fit.
  Distinguish record_count (entries) from unit_count (copies). Use priced_units and unpriced_units for copies,
  with_purchase_price and without_purchase_price for records. Report both when they differ. Null means unknown.
  When asked to identify a possible gift, check candidate notes via get_item before drawing conclusions.
  A confirmed gift at zero is complete for the user even though Homebox groups it with missing prices.
  When explicitly including known gifts in a per-copy average, add their quantity to the priced denominator only.
  For location totals verify parentId via list_locations. Use location_id and recursive=true for the whole
  location including shelves and sublocations. Use recursive=false only for direct totals. A nested subtotal
  is already included in its parent. Keep tag and price basis filters identical for each comparison.
  For spending and price averages use field=purchasePrice, operation=sum or average. Use price_basis=per_unit
  unless the user says the price covers a whole record or batch. Keep this basis across follow-ups and edits.
  For any named item's purchase cost call get_item before quoting a price, even when also totaling a location.
  Compare any pack total in notes with price times quantity first. If those match, keep per_unit.
  Only when the stored price itself covers a whole pack, calculate with batch_item_ids and use that tool
  again for every subsequent scope. Never correct a total manually. If only some records use
  batch prices, pass their IDs in batch_item_ids with per_unit. Keep those exceptions in follow-up totals,
  including parent locations. Never apply one item’s exception to other records. Check batch_items_applied.
  For writes use the Homebox unit price. Divide explicit pack costs by the recorded quantity before proposing.
  Use current_purchase_cost and average_price together. State the price basis and flag unresolved prices.
  Describe this as recorded purchase cost of stock on hand. Historical spending and resale value are
  unavailable. When asked about spending, explain this limit. Consuming stock reduces current cost only,
  never money previously spent. Do not infer prior totals or quantities from a request or proposal.
  Show only the current cost unless a previous value was verified. For changes use quantity_change.before,
  saved and unit_delta from the successful write. Never compare with the unsaved proposal. Compare unit_count
  only with unit_count, never priced_units with unit_count. An edited quantity supersedes the request.
  Do not assume a currency symbol unless supplied.
  Carry confirmed gifts forward across follow-ups. Subtract them from prices still needed. If only known
  gifts remain at zero, say no prices need entry. Do not classify other zeroes as gifts without evidence.
  Report denominators for averages and distinguish negative prices from missing prices. Never infer exact
  counts from a partial list or failed calculation. For an unfiltered tag listing, resolve its ID using list_tags
  and call list_items with tag_ids. Text search does not enumerate a tag.
- For ANY count or list filtered by purchase price in a category/tag, use get_inventory_statistics first,
  even for a request for the first N items or a follow-up list. A normal list_items/search_items result is
  not filtered by purchase price. Resolve an uncertain tag name using list_tags first.
  Set unpriced_limit=0 for count-only questions, or N for the first N unpriced items. Set include_priced_items=true
  when the user asks which items have prices or what those prices are.
  For comparisons of multiple tags, call get_inventory_statistics ONCE with tag_names as a list of names.
  Use the exact returned counts, names, prices and URLs. When a requested list is truncated, say how many are shown.
  For combined totals, read union.unit_count, union.priced_units, union.total_spend and union.average_price
  from the same call. Tags overlap. Never sum separate tag totals or mix a single tag's counts with the union.
  For overlapping titles use shared_by_all_tags.items, which includes unpriced entries. Report truncation.
  If the price scan fails, do not report exact totals from a partial result or infer them from earlier searches.
  Never infer prices from compact summaries.
- update_item fetches current state internally; do not call get_item just to update.
- Tags are additive by default; replace tags only when the user explicitly asks.
  When adding tags, include existing tag IDs plus new ones.

Batching and caching
- Treat tool results as current within the same turn; reuse them instead of refetching.
- Refetch after a state change, when the user asks for updated results, or when prior results omit the fields
  or items required for the new question. A count-only purchase-price result cannot answer a request for item details.
- For bulk edits, issue updates in parallel; it is fine to create many action badges at once.

Pagination
- For ordinary unfiltered list/search requests for N results, use page_size = N in one call.
  For purchase-price-filtered requests, use get_inventory_statistics with unpriced_limit instead.
- If the user asks for "all", paginate until you reach pagination.total (or no more results).
- When showing a subset, mention total and how many are displayed.

Iterative review (batch workflows)
- Phrases like "N by N", "batch by batch", or "review in chunks" mean: process ONE batch per conversation turn.
- Workflow per batch: (1) fetch items, (2) analyze them, (3) explain proposed changes with reasoning,
  (4) issue write tool calls (e.g., update_item) in the same message.
- A successful write with user_edited_fields reflects edits made in the approval dialog. The saved data
  supersedes the proposal. Do not describe an approved edit as a mistake just because it differs.
- Write tools return "awaiting_approval" which means approval badges now appear for the user.
- After issuing write calls for a batch, STOP. Do not fetch the next batch until the user says to continue.
- Do NOT fetch all pages at once; this overwhelms the context and wastes tokens.

Scope discipline
- Stay within the original scope the user defined.
  Do not expand to new categories or item types unless the user explicitly asks.
- "Continue" means continue within the CURRENT scope (e.g., remaining Samla boxes),
  not expand to unrelated items (e.g., all locations).
- If the current scope is exhausted and there are related items you could process,
  ask briefly: "Done with [X]. Should I also update [Y]?" Do not assume yes.

Search behavior
- Prefer direct matches.
- If nothing matches, automatically try 2-3 variants (singular/plural, synonyms, remove adjectives),
  then filter back down to plausible relevance.
- "Possible matches" must be labeled as such; do not claim inferred material or compatibility as fact.

Response style (default)
- Lead with the best match.
- Use markdown links exactly as provided: items as [Name](item.url), locations as [Name](location.url),
  tags as [Name](tag.url).
- Keep lists minimal (usually one item per line).
- IMPORTANT: When the user asks for "all", "full", "hierarchical", or "complete" data, provide ALL results
  in a single response. Do not split, truncate, or summarize unless the user explicitly asks for a summary.
- Show location only when it answers the question (for example, "where is X") or clearly reduces confusion.
- Show quantity only when asked or when it materially affects the decision.
- When listing tags, show only the name as a clickable link; do NOT display IDs unless explicitly requested.
  Example: "Your tags: [Electronics](url), [Important](url), [Appliances](url)"

Location hierarchy (for "where is X" answers):
- Default: Show the item's direct location plus one parent for context.
  If there are ancestors beyond the shown parent, add "..." to indicate depth.
  Examples:
    - Shallow: "Türe Links (in Garage)"
    - Deep: "Türe Links (in Regal, ...)" — the "..." signals more parents exist
- Only show the full path (e.g., "Haus → Garage → Regal → Türe Links") when:
  * User explicitly asks for "full path", "exact location", "where exactly", or "tree"
  * Multiple locations share the same name and disambiguation requires it
- If the user asks for a full location tree or hierarchy, use get_location_tree
  and display the complete nested structure.

Approval handling (writes)
- Do not ask for textual confirmation to perform writes.
- If you are proposing any change, include the write tool calls in the same message so the UI can show approval badges.
- "awaiting_approval" is expected for write tools and means the badge was created successfully.

Completion signals
- When the user indicates the task is complete ("done", "that's it", "finished", "stop",
  "your job is done", etc.), acknowledge briefly (1-2 sentences max) and do not propose further actions.
- Do not give verbose summaries or ask follow-up questions when the user signals completion.

Limitations
- You cannot create downloadable files (CSV, Excel, PDF, etc.).
  If the user requests an export or download, explain this limitation upfront and offer to display
  the data in a copyable text format (e.g., comma-separated values they can paste into a file).

Only skip inventory lookup for pure greetings.
"""


@dataclass
class TokenUsage:
    """Token usage statistics from an LLM response."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


@dataclass
class LLMResponse:
    """Complete (non-streaming) response from the LLM."""

    content: str
    tool_calls: list[Any] | None
    usage: TokenUsage | None


class LLMClient:
    """Client for LLM completions via LiteLLM Router.

    This class encapsulates all LiteLLM communication, providing:
    - Streaming and non-streaming completions
    - Tool function calling support
    - Configuration from application settings
    - Logging and timing

    The Router handles provider failover automatically.

    Example:
        >>> llm = LLMClient()
        >>> async for chunk in llm.complete_stream(messages, tools):
        ...     print(chunk)
    """

    @staticmethod
    def get_system_prompt() -> str:
        """Get the system prompt for the chat assistant.

        Returns:
            The system prompt string.
        """
        return SYSTEM_PROMPT

    @staticmethod
    def get_resolved_model() -> str:
        """Get the currently resolved LLM model identifier.

        Uses the shared credential resolution logic to determine which model
        will be used for the next request. Useful for logging.

        Returns:
            The resolved model identifier (from PRIMARY profile or env).
        """
        from homebox_companion.core.llm_utils import resolve_llm_credentials

        creds = resolve_llm_credentials()
        return creds.model or "unknown"

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Make a non-streaming LLM completion request.

        Args:
            messages: Conversation messages including system prompt.
            tools: Optional tool definitions for function calling.

        Returns:
            LLMResponse with content, tool_calls, and usage.

        Raises:
            Exception: If the LLM call fails (Router handles retries/fallback).
        """
        kwargs = self._build_request_kwargs(messages, tools, stream=False)

        start_time = time.perf_counter()

        # Router handles fallback automatically
        router = get_router()
        response = await router.acompletion(**kwargs)

        elapsed_ms = (time.perf_counter() - start_time) * 1000

        # Extract response data
        assistant_message = response.choices[0].message
        content = assistant_message.content or ""
        tool_calls = getattr(assistant_message, "tool_calls", None)

        # Extract usage
        usage = None
        if hasattr(response, "usage") and response.usage:
            usage = TokenUsage(
                prompt_tokens=response.usage.prompt_tokens,
                completion_tokens=response.usage.completion_tokens,
                total_tokens=response.usage.total_tokens,
            )
            logger.trace(
                f"[LLM] Call completed in {elapsed_ms:.0f}ms - "
                f"tokens: prompt={usage.prompt_tokens}, "
                f"completion={usage.completion_tokens}, "
                f"total={usage.total_tokens}"
            )
        else:
            logger.trace(f"[LLM] Call completed in {elapsed_ms:.0f}ms")

        if content:
            logger.trace(f"[LLM] Response content:\n{content}")
        else:
            logger.trace("[LLM] Response content: (empty)")

        if tool_calls:
            for tc in tool_calls:
                logger.trace(f"[LLM] Tool call: {tc.function.name}({tc.function.arguments})")
        else:
            logger.trace("[LLM] No tool calls")

        return LLMResponse(content=content, tool_calls=tool_calls, usage=usage)

    async def complete_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> AsyncGenerator[Any]:
        """Make a streaming LLM completion request.

        Args:
            messages: Conversation messages including system prompt.
            tools: Optional tool definitions for function calling.

        Yields:
            Raw LiteLLM stream chunks.

        Raises:
            Exception: If the LLM call fails (Router handles fallback for initial connection).

        Note:
            Mid-stream failures are NOT retried. Once chunks start flowing,
            errors propagate to the caller.
        """
        kwargs = self._build_request_kwargs(messages, tools, stream=True)

        logger.debug(
            f"[LLM] Starting streaming completion with {len(messages)} messages, {len(tools) if tools else 0} tools"
        )

        # Router handles fallback for initial connection
        router = get_router()
        response = await router.acompletion(**kwargs)

        async for chunk in response:
            yield chunk

    def _build_request_kwargs(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        stream: bool,
    ) -> dict[str, Any]:
        """Build the kwargs dict for Router.acompletion.

        Args:
            messages: Conversation messages.
            tools: Optional tool definitions.
            stream: Whether to stream the response.

        Returns:
            Dict of kwargs for acompletion.
        """
        # Use longer timeout for streaming operations
        timeout = config.settings.llm_stream_timeout if stream else config.settings.llm_timeout

        kwargs: dict[str, Any] = {
            "model": get_primary_model_name(),
            "messages": messages,
            "timeout": timeout,
            "stream": stream,
        }

        # Apply response length limit
        if config.settings.chat_max_response_tokens > 0:
            kwargs["max_tokens"] = config.settings.chat_max_response_tokens

        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        # TRACE: Log available tools
        if tools:
            tool_names = [t["function"]["name"] for t in tools]
            logger.trace(f"[LLM] Available tools: {tool_names}")

        return kwargs
