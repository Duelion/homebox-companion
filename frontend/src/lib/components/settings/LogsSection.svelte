<script lang="ts">
	/**
	 * LogsSection - Application logs, frontend logs, chat transcript, and LLM debug log.
	 *
	 * Uses the reusable LogPanel component for consistent UI across all sections.
	 */
	import FileText from '@lucide/svelte/icons/file-text';
	import Monitor from '@lucide/svelte/icons/monitor';
	import MessageSquare from '@lucide/svelte/icons/message-square';
	import Code from '@lucide/svelte/icons/code';
	import ChevronDown from '@lucide/svelte/icons/chevron-down';
	import { settingsService } from '#lib/workflows/settings.svelte';
	import { chatStore } from '#lib/stores/chat.svelte';
	import LogViewer from '#lib/components/LogViewer.svelte';
	import RemoteLogPanel from './RemoteLogPanel.svelte';
	import Activity from '@lucide/svelte/icons/activity';
	import LogPanel from '#lib/components/settings/LogPanel.svelte';

	const service = settingsService;
	const logsId = $props.id();

	// Main section expansion state
	let showLogsSection = $state(false);

	// Chat transcript state (local to this component)
	let showChatTranscript = $state(false);
</script>

{#snippet logsIcon(className: string)}
	<FileText class={className} strokeWidth={1.5} />
{/snippet}

<section class="space-y-4 card">
	<h2 class="flex items-center gap-2 text-body-lg font-semibold text-neutral-100">
		{@render logsIcon('h-5 w-5 text-primary-400')}
		Logs & Debugging
	</h2>

	<p class="text-body-sm text-neutral-400">
		Server logs cover the whole installation and may include sensitive data from other collections.
		Downloads include the entire selected file, regardless of filters.
	</p>

	<button
		type="button"
		class="flex w-full items-center gap-2 rounded-xl border border-neutral-700 bg-neutral-800/50 px-4 py-3 text-neutral-400 transition-all hover:bg-neutral-700 hover:text-neutral-100"
		onclick={() => {
			showLogsSection = !showLogsSection;
			if (!showLogsSection) service.clearRemoteLogs();
		}}
		aria-expanded={showLogsSection}
		aria-controls={logsId}
	>
		{@render logsIcon('h-5 w-5 text-primary-400')}
		<span>{showLogsSection ? 'Hide Logs' : 'View Logs'}</span>
		<ChevronDown
			class="ml-auto transition-transform {showLogsSection ? 'rotate-180' : ''}"
			size={16}
		/>
	</button>

	<div id={logsId} hidden={!showLogsSection} class="space-y-4">
		{#if showLogsSection}
			<RemoteLogPanel
				title="Application Logs"
				toggleLabel="Show Server Logs"
				emptyMessage="No server logs available."
				panel={service.serverLogs}
				kind="application"
				icon={FileText}
			/>
			<RemoteLogPanel
				title="MCP Activity"
				toggleLabel="Show MCP Activity"
				emptyMessage="No MCP activity recorded yet."
				description="Filter recent tool calls and connection events."
				panel={service.mcpActivity}
				kind="mcp"
				icon={Activity}
			/>

			<!-- Frontend Logs -->
			<LogPanel
				title="Frontend Logs"
				toggleLabel="Show Frontend Logs"
				description="Browser console logs stored in memory. Cleared on page refresh."
				isExpanded={service.showFrontendLogs}
				onToggle={() => service.toggleFrontendLogs()}
				isEmpty={service.frontendLogs.length === 0}
				emptyMessage="No frontend logs available. Logs will appear here as you use the app."
				subtitleLeft="In-memory buffer"
				subtitleRight={`${service.frontendLogs.length} ${service.frontendLogs.length === 1 ? 'entry' : 'entries'}`}
				fullscreenSubtitle={`In-memory buffer • ${service.frontendLogs.length} ${service.frontendLogs.length === 1 ? 'entry' : 'entries'}`}
				onRefresh={() => service.refreshFrontendLogs()}
				onExport={() => service.exportFrontendLogs()}
				onClear={() => service.clearFrontendLogs()}
				hasFullscreen={true}
			>
				{#snippet icon()}
					<Monitor class="size-4 text-neutral-400" size={16} strokeWidth={1.5} />
				{/snippet}
				<LogViewer source={{ type: 'frontend', entries: service.frontendLogs }} />
				{#snippet fullscreenContent()}
					<LogViewer source={{ type: 'frontend', entries: service.frontendLogs }} maxHeight="" />
				{/snippet}
			</LogPanel>

			<!-- Chat Transcript -->
			<LogPanel
				title="Chat Transcript"
				toggleLabel="Show Chat Transcript"
				description="Export your conversation history. Clear chat from the chat window."
				isExpanded={showChatTranscript}
				onToggle={() => (showChatTranscript = !showChatTranscript)}
				isEmpty={chatStore.messageCount === 0}
				emptyMessage="No chat messages. Start a conversation in the chat window."
				subtitleLeft="Conversation history"
				subtitleRight={`${chatStore.messageCount} ${chatStore.messageCount === 1 ? 'message' : 'messages'}`}
				fullscreenSubtitle={`Conversation history • ${chatStore.messageCount} ${chatStore.messageCount === 1 ? 'message' : 'messages'}`}
				onExport={() => service.exportChatTranscript()}
				exportDisabled={chatStore.messageCount === 0}
				hasFullscreen={true}
			>
				{#snippet icon()}
					<MessageSquare class="size-4 text-neutral-400" size={16} strokeWidth={1.5} />
				{/snippet}
				<LogViewer source={{ type: 'json', data: chatStore.messages }} />
				{#snippet fullscreenContent()}
					<LogViewer source={{ type: 'json', data: chatStore.messages }} maxHeight="" />
				{/snippet}
			</LogPanel>

			<RemoteLogPanel
				title="LLM Debug Log"
				toggleLabel="Show LLM Debug Log"
				emptyMessage="No LLM debug log files found."
				description={service.config?.log_llm_content === undefined
					? 'Vision logging status is unknown. Files may contain private prompts and responses.'
					: service.config.log_llm_content
						? 'Vision text logging is on. Prompts and responses can contain private inventory data. Chat records contain metadata only.'
						: 'Vision text logging is off. Older files may contain private prompts and responses.'}
				panel={service.llmDebugLog}
				kind="llm"
				icon={Code}
			/>
		{/if}
	</div>
</section>
