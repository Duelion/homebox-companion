<script lang="ts">
	import { llmProfiles, type ProfileCapabilities } from '#lib/api/settings';
	import InfoTooltip from '#lib/components/InfoTooltip.svelte';

	let {
		legacy,
		role,
		model,
		base,
		effort = $bindable(),
		raw = $bindable(),
		valid = $bindable(),
		onedit,
	}: {
		legacy: boolean;
		role: string;
		model: string;
		base: string;
		effort: string;
		raw: string;
		valid: boolean;
		onedit: () => void;
	} = $props();

	const examples: Record<string, unknown> = {
		reasoning_effort: 'low',
		verbosity: 'medium',
		temperature: 1,
		top_p: 1,
		top_k: 40,
		min_p: 0.05,
		seed: 42,
		frequency_penalty: 0,
		presence_penalty: 0,
		repeat_penalty: 1.1,
		thinking: { type: 'disabled' },
		chat_template_kwargs: { enable_thinking: false },
	};
	let info = $state<ProfileCapabilities>();
	let pending = $state(false);
	let error = $state('');
	let expanded = $state(false);
	let operation = $state('Chat');
	const formats: Record<string, string> = {
		Chat: 'Conversation and tools',
		'Photo analysis': 'Photos and structured JSON',
		'AI correction': 'Retained photos and correction instructions',
		'JSON repair': 'Original input (may include photos), prior response and repair instructions',
		'Connection test': 'Short text request, no failover',
	};
	let advanced = $derived(raw.trim() !== '' && raw.trim() !== '{}');
	let override = $derived(info?.override ?? false);
	let levels = $derived(info?.levels ?? []);
	let problem = $derived(error || info?.error || '');
	let locked = $derived(!!problem || pending);
	$effect(() => {
		const name = model.trim();
		const data = {
			model: name,
			disable_workers_ai_gemma_thinking: legacy,
			api_base: base.trim() || null,
			advanced_json: raw.trim() || '{}',
			reasoning_effort: effort || null,
		};
		const controller = new AbortController();
		error = '';
		if (base.includes('?')) {
			error =
				'Enter the API root without a query string. Configure query parameters on the gateway.';
			info = undefined;
			pending = false;
			return;
		}
		if (!name) {
			info = undefined;
			pending = false;
			return;
		}
		pending = true;
		const timer = setTimeout(() => {
			void llmProfiles
				.capabilities(data, controller.signal)
				.then((result) => {
					if (controller.signal.aborted) return;
					info = result;
					if (result.error && advanced) expanded = true;
				})
				.catch(() => {
					if (!controller.signal.aborted) {
						info = undefined;
						error = 'Could not verify settings. Check the model and API base URL.';
					}
				})
				.finally(() => {
					if (!controller.signal.aborted) pending = false;
				});
		}, 180);
		return () => {
			controller.abort();
			clearTimeout(timer);
		};
	});
	$effect(() => {
		valid = !locked;
	});
	function edit(key?: string) {
		if (locked) return;
		const parsed = JSON.parse(raw.trim() || '{}');
		if (key && !(key in parsed))
			parsed[key] = key === 'reasoning_effort' ? (levels[0] ?? 'low') : examples[key];
		raw = JSON.stringify(parsed, null, 2);
		onedit();
	}
</script>

<div class="space-y-3">
	<div>
		<div class="mb-1 flex items-center gap-1">
			<label class="text-body-sm font-medium text-neutral-300" for="reasoning-effort">
				Reasoning effort
			</label>
			<InfoTooltip
				text={levels.length
					? 'Provider default leaves effort unset. Custom endpoints may differ.'
					: info?.effort_known
						? 'LiteLLM lists no supported reasoning levels for this model.'
						: 'LiteLLM has no verified effort levels for this model.'}
			/>
		</div>
		<select
			id="reasoning-effort"
			class="input-sm"
			value={override ? '' : effort}
			disabled={!levels.length || override || pending}
			onchange={(e) => (effort = e.currentTarget.value)}
		>
			<option value="">
				{override ? 'Configured in Advanced' : levels.length ? 'Provider default' : 'Unavailable'}
			</option>
			{#each levels as level (level)}<option value={level}>{level}</option>{/each}
		</select>
	</div>
	<details bind:open={expanded} class="rounded-xl border border-neutral-700 bg-neutral-950/40 px-3">
		<summary class="min-h-touch cursor-pointer py-3 text-body-sm font-medium text-neutral-200">
			Advanced parameters{advanced ? ' · Custom' : ''}
		</summary>
		<div class="space-y-2 pb-3">
			<p class="text-caption text-neutral-400">
				JSON options for this profile.
				<a
					href="https://docs.litellm.ai/docs/completion/input"
					target="_blank"
					rel="noreferrer"
					class="text-primary-400 underline"
				>
					LiteLLM parameters
				</a>
				and
				<a
					href="https://docs.litellm.ai/docs/completion/provider_specific_params"
					target="_blank"
					rel="noreferrer"
					class="text-primary-400 underline"
				>
					provider options
				</a>.
			</p>
			<select
				class="input-sm"
				aria-label="Add parameter"
				disabled={!valid || !info?.parameters.length}
				onchange={(e) => {
					edit(e.currentTarget.value);
					e.currentTarget.value = '';
				}}
			>
				<option value="">Add parameter…</option>
				{#each info?.parameters ?? [] as key (key)}
					<option value={key}>{key}</option>
				{/each}
			</select>
			<textarea
				aria-label="Advanced JSON"
				class="input-sm min-h-32 font-mono"
				spellcheck="false"
				rows="5"
				placeholder={'{}'}
				bind:value={raw}></textarea>
			<div class="flex flex-wrap items-center justify-between gap-2 text-body-sm">
				<button
					type="button"
					class="min-h-touch text-primary-400 disabled:text-neutral-500"
					disabled={locked || !model.trim()}
					onclick={() => edit()}
				>
					Format
				</button>
				<button
					type="button"
					class="min-h-touch text-neutral-300"
					onclick={() => {
						raw = '';
						onedit();
					}}
				>
					Clear
				</button>
			</div>
			{#if !locked && info}
				<p class="text-caption text-success-400">
					Valid settings · {override
						? 'Advanced overrides reasoning'
						: effort
							? 'From selector'
							: 'Provider default'}
				</p>
				<p class="text-caption text-neutral-400">
					Preview · {role === 'fallback'
						? 'Fallback'
						: role === 'primary'
							? 'Primary'
							: 'Inactive draft'}
				</p>
				<select
					class="input-sm"
					aria-label="Preview operation"
					oninput={(e) => e.stopPropagation()}
					bind:value={operation}
				>
					{#each Object.keys(formats) as name (name)}<option value={name}>{name}</option>{/each}
				</select>
				<p class="text-caption text-neutral-400">
					{formats[operation]}
					{#if operation !== 'Connection test' && role === 'fallback'}
						· Uses this profile’s own overrides on failover.{/if}
				</p>
				{#each Object.entries(info.sources ?? {}) as [key, source] (key)}
					<p class="text-caption text-neutral-300">{key} · {source}</p>
				{/each}
				<p class="sr-only">Inference overrides</p>
				<pre class="text-caption break-all whitespace-pre-wrap text-neutral-300">{JSON.stringify(
						info.preview,
						null,
						2
					)}</pre>
				<p class="text-caption text-neutral-400">
					Only inference overrides are shown. A successful test confirms request acceptance.
					Providers may ignore options.
				</p>
				{#if !info.known || info.preview.extra_body || (!info.effort_known && override) || base.trim()}<p
						class="text-caption text-warning-400"
					>
						Provider-specific options are unverified for this endpoint.
					</p>{/if}
			{/if}
		</div>
	</details>
	{#if problem}<p role="alert" class="text-body-sm text-error-400">{problem}</p>{/if}
	{#if effort && (!levels.includes(effort) || override)}<button
			type="button"
			class="min-h-touch text-body-sm text-primary-400"
			onclick={() => {
				effort = '';
				onedit();
			}}
		>
			Reset reasoning to provider default
		</button>{/if}
</div>
