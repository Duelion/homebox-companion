<script lang="ts">
	import type FileText from '@lucide/svelte/icons/file-text';
	import ChevronDown from '@lucide/svelte/icons/chevron-down';
	import type { RemoteLog } from '#lib/workflows/settings.svelte';
	import LogViewer from '#lib/components/LogViewer.svelte';
	import LogPanel from './LogPanel.svelte';
	import ActivityRow from './ActivityRow.svelte';

	let {
		panel,
		kind,
		title,
		toggleLabel,
		description,
		emptyMessage,
		icon: Icon,
	}: {
		panel: RemoteLog;
		kind: 'application' | 'mcp' | 'llm';
		title: string;
		toggleLabel: string;
		description?: string;
		emptyMessage: string;
		icon: typeof FileText;
	} = $props();

	const file = $derived(panel.file);
	const fields = $derived(
		kind === 'mcp' ? ['tool', 'endpoint', 'action', 'result'] : ['interaction', 'model', 'result']
	);
	const labels: Record<string, string> = {
		tool: 'Tool',
		endpoint: 'Endpoint',
		action: 'Action',
		result: 'Result',
		interaction: 'Interaction',
		model: 'Model',
	};
	let filters = $state<Record<string, string>>({});
	function clearFilters() {
		filters = Object.fromEntries(fields.map((key) => [key, '']));
	}
	const parsed = $derived.by(() => {
		const events: { data: Record<string, unknown>; values: Record<string, string> }[] = [];
		const unreadable: string[] = [];
		if (kind !== 'application') {
			for (const line of file?.logs.split('\n') ?? []) {
				if (!line.trim()) continue;
				try {
					const data = JSON.parse(line);
					if (typeof data?.timestamp === 'string' && Number.isFinite(Date.parse(data.timestamp))) {
						const values: Record<string, string> = {};
						for (const key of fields) values[key] = typeof data[key] === 'string' ? data[key] : '';
						if (kind === 'llm') {
							values.interaction ||= 'legacy';
							values.result ||= data.error_type ? 'error' : 'ok';
						}
						if (kind === 'llm' || (values.action && values.endpoint && values.result)) {
							events.push({ data, values });
							continue;
						}
					}
				} catch {
					// Historical records or an incomplete final line.
				}
				unreadable.push(line);
			}
		}
		return { events: events.reverse(), unreadable };
	});
	const visible = $derived(
		parsed.events.filter(({ values }) =>
			fields.every((key) => !filters[key] || values[key] === filters[key])
		)
	);
	const active = $derived(fields.some((key) => filters[key]));
	const count = $derived.by(() => {
		if (!file) return '';
		const lines = file.logs.split('\n').length - Number(file.logs.endsWith('\n'));
		if (!file.truncated) return `${lines} lines`;
		return file.total_lines === null
			? `Last ${lines} lines · limited preview`
			: `Last ${lines} of ${file.total_lines} lines`;
	});
</script>

{#snippet viewer(fullscreen: boolean)}
	{#if file?.truncated && !file.logs}
		<p class="text-body-sm text-neutral-400">
			The latest entry exceeds the preview limit. Download the file to read it.
		</p>
	{:else if kind === 'application'}
		<LogViewer
			source={{ type: 'backend', logs: file?.logs ?? '' }}
			maxHeight={fullscreen ? '' : undefined}
		/>
	{:else}
		<div class="space-y-3">
			<div class="grid grid-cols-2 gap-2 lg:grid-cols-4">
				{#each fields as key (key)}
					{const options = $derived(
						new Set(parsed.events.map((row) => row.values[key]).filter(Boolean))
					)}
					<label class="min-w-0 space-y-1 text-caption text-neutral-400">
						<span>{labels[key]}</span>
						<span class="relative block">
							<select
								class="input-sm min-h-touch min-w-0 appearance-none truncate pr-8 scheme-dark"
								bind:value={filters[key]}
							>
								<option value="">All</option>
								{#if filters[key] && !options.has(filters[key])}
									<option value={filters[key]}>{filters[key]}</option>
								{/if}
								{#each [...options].sort() as value (value)}
									<option {value}>{value}</option>
								{/each}
							</select>
							<ChevronDown
								aria-hidden="true"
								size={16}
								class="pointer-events-none absolute top-1/2 right-2 -translate-y-1/2 text-neutral-400"
							/>
						</span>
					</label>
				{/each}
			</div>
			<div class="flex items-center justify-between gap-2 text-caption text-neutral-400">
				<span aria-live="polite">
					{visible.length} shown · Newest first{#if parsed.unreadable.length}
						· {parsed.unreadable.length} unreadable{/if}
				</span>
				{#if active}
					<button
						type="button"
						class="min-h-touch text-primary-400 hover:underline"
						onclick={clearFilters}
					>
						Clear filters
					</button>
				{/if}
			</div>
			<div
				class="divide-y divide-neutral-700/60 overflow-y-auto rounded-lg border border-neutral-700 bg-neutral-900 {fullscreen
					? ''
					: 'max-h-96'}"
			>
				{#each visible as event (event)}
					<ActivityRow data={event.data} values={event.values} />
				{:else}
					{#if active}<p class="p-4 text-center text-body-sm text-neutral-400">
							No matching events in the loaded activity.
						</p>{/if}
				{/each}
				{#if !active && parsed.unreadable.length}
					{#key file}
						{let revealed = $state(false)}
						<button
							type="button"
							class="min-h-touch px-3 text-body-sm text-primary-400 hover:underline"
							aria-expanded={revealed}
							onclick={() => (revealed = !revealed)}
						>
							{revealed ? 'Hide' : 'Show'} unreadable lines
						</button>
						{#if revealed}
							<pre
								class="overflow-x-auto p-3 font-mono text-caption text-neutral-300">{parsed.unreadable.join(
									'\n'
								)}</pre>
						{/if}
					{/key}
				{/if}
			</div>
		</div>
	{/if}
{/snippet}

<LogPanel
	{title}
	{toggleLabel}
	{description}
	{emptyMessage}
	isExpanded={panel.open}
	onToggle={() => {
		clearFilters();
		return panel.toggle();
	}}
	isLoading={panel.loading}
	error={panel.error}
	downloadError={panel.downloadError}
	isEmpty={!file?.logs && !file?.truncated}
	subtitleLeft={file?.filename ?? undefined}
	subtitleRight={count}
	fullscreenSubtitle={file?.filename ?? undefined}
	onRefresh={() => panel.refresh()}
	refreshLoading={panel.loading}
	refreshDisabled={panel.downloading}
	onDownload={() => panel.download()}
	downloadDisabled={!file?.filename || panel.downloading || panel.loading}
	hasFullscreen={true}
>
	{#snippet icon()}<Icon class="size-4 text-neutral-400" strokeWidth={1.5} />{/snippet}
	{@render viewer(false)}
	{#snippet fullscreenContent()}{@render viewer(true)}{/snippet}
</LogPanel>
