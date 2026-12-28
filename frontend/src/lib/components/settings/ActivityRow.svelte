<script lang="ts">
	import ChevronRight from '@lucide/svelte/icons/chevron-right';
	let { data, values }: { data: Record<string, unknown>; values: Record<string, string> } =
		$props();
	let expanded = $state(false);
	const duration = $derived(data.duration_ms ?? data.latency_ms);
	const timestamp = $derived(String(data.timestamp));
	function statusColor(result: string) {
		if (['ok', 'completed'].includes(result)) return 'bg-success-500/10 text-success-400';
		if (['continued', 'input_required', 'in_progress'].includes(result))
			return 'bg-primary-500/10 text-primary-300';
		if (['busy', 'partial', 'rate_limited', 'upstream_rate_limited'].includes(result))
			return 'bg-warning-500/10 text-warning-400';
		return 'bg-error-500/10 text-error-400';
	}
</script>

<details class="group" bind:open={expanded}>
	<summary class="cursor-pointer list-none space-y-1.5 p-3 hover:bg-neutral-800">
		<div class="flex flex-wrap items-center gap-2 text-caption text-neutral-400">
			<ChevronRight size={14} class="transition-transform group-open:rotate-90" />
			<time datetime={timestamp}>{new Date(timestamp).toLocaleString()}</time>
			<span class="break-all">{values.endpoint || values.model}</span>
			<span
				class="ml-auto rounded-md px-2 py-0.5 font-medium break-all {statusColor(values.result)}"
			>
				{values.result}
			</span>
		</div>
		<div class="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-caption text-neutral-400">
			<span class="font-mono text-body-sm break-all text-neutral-100">
				{values.tool || values.action || values.interaction}
			</span>
			{#if values.tool}<span class="capitalize">{values.action}</span>{/if}
			{#if data.replay === true}<span class="text-primary-300">Replay</span>{/if}
			{#if typeof duration === 'number'}<span>{duration} ms</span>{/if}
			{#if typeof data.total_tokens === 'number'}<span>{data.total_tokens} tokens</span>{/if}
			{#if typeof data.error_type === 'string'}<span class="break-all text-error-400">
					{data.error_type}
				</span>{/if}
			{#if typeof data.upstream_calls === 'number'}<span>{data.upstream_calls} upstream</span>{/if}
			{#if typeof data.retries === 'number' && data.retries > 0}<span>
					{data.retries} retries
				</span>{/if}
			{#if typeof data.response_bytes === 'number'}<span>
					{data.response_bytes.toLocaleString()} B
				</span>{/if}
			{#if typeof data.request_id === 'string' && data.request_id !== '-'}<span class="break-all">
					Request {data.request_id}
				</span>{/if}
		</div>
	</summary>
	{#if expanded}
		{#if typeof data.receipt_ref === 'string'}<p
				class="px-3 text-caption break-all text-neutral-300"
			>
				Receipt reference <code>{data.receipt_ref}</code>
			</p>{/if}
		<pre class="overflow-x-auto p-3 font-mono text-caption text-neutral-300">{JSON.stringify(
				data,
				null,
				2
			)}</pre>
	{/if}
</details>
