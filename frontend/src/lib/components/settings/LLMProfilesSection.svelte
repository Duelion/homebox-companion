<script lang="ts">
	/**
	 * LLMProfilesSection - Manage AI model profiles.
	 *
	 * Allows users to configure multiple LLM providers and switch between them.
	 */
	import { ApiError } from '#lib/api/client';
	import { onMount, onDestroy, tick } from 'svelte';
	import FlaskConical from '@lucide/svelte/icons/flask-conical';
	import Plus from '@lucide/svelte/icons/plus';
	import Check from '@lucide/svelte/icons/check';
	import Zap from '@lucide/svelte/icons/zap';
	import Pencil from '@lucide/svelte/icons/pencil';
	import Trash2 from '@lucide/svelte/icons/trash-2';
	import { llmProfiles, type LLMProfile, type ProfileStatus } from '#lib/api/settings';
	import Button from '#lib/components/Button.svelte';
	import InferenceOptions from './InferenceOptions.svelte';
	import Modal from '#lib/components/Modal.svelte';

	// State
	let profiles = $state<LLMProfile[]>([]);
	let loading = $state(true);
	let sectionError = $state<string | null>(null);
	let formError = $state<string | null>(null);
	let formErrorElement = $state<HTMLDivElement>();
	let testingProfile = $state<string | null>(null);
	let testResult = $state<{ success: boolean; message: string } | null>(null);

	// Edit modal state
	let showModal = $state(false);
	let editingProfile = $state<LLMProfile | null>(null);
	let formName = $state('');
	let formModel = $state('');
	let formApiKey = $state('');
	let formApiBase = $state('');
	let effort = $state('');
	let advanced = $state('');
	let keepLegacy = $state(false);
	const legacy = $derived(
		keepLegacy &&
			editingProfile?.model === formModel &&
			(editingProfile?.api_base ?? '') === formApiBase.trim()
	);
	let valid = $state(false);
	let draftVersion = 0;
	let formStatus = $state<ProfileStatus>('off');

	let clearKey = $state(false);
	let inheritKey = $state(false);
	let confirmation = $state<{ from?: string; test: boolean; to: string; model: string } | null>(
		null
	);
	let draftResult = $state('');
	let testingDraft = $state(false);
	let saving = $state(false);
	let disposed = false;
	let editorGeneration = 0;
	let loadGeneration = 0;
	let testTimeoutId: ReturnType<typeof setTimeout> | null = null;

	onMount(async () => {
		await loadProfiles();
	});

	onDestroy(() => {
		disposed = true;
		editorGeneration++;
		loadGeneration++;
		if (testTimeoutId) {
			clearTimeout(testTimeoutId);
		}
	});

	async function loadProfiles(errorPrefix = '') {
		if (disposed) return;
		const operation = ++loadGeneration;
		const isCurrent = () => !disposed && operation === loadGeneration;
		loading = true;
		sectionError = null;
		try {
			const result = await llmProfiles.list();
			if (isCurrent()) profiles = result.profiles;
		} catch (e) {
			if (isCurrent()) {
				const message = e instanceof Error ? e.message : 'Failed to load profiles';
				sectionError = errorPrefix + message;
			}
		} finally {
			if (isCurrent()) loading = false;
		}
	}

	function openCreateModal() {
		editorGeneration++;
		formError = null;
		saving = false;
		editingProfile = null;
		formName = '';
		formModel = '';
		formApiKey = '';
		formApiBase = '';
		effort = '';
		advanced = '';
		valid = false;
		formStatus = 'off';
		clearKey = false;
		inheritKey = false;
		confirmation = null;
		draftResult = '';
		showModal = true;
	}

	function openEditModal(profile: LLMProfile) {
		editorGeneration++;
		formError = null;
		saving = false;
		editingProfile = profile;
		keepLegacy = !!profile.disable_workers_ai_gemma_thinking;
		formName = profile.name;
		formModel = profile.model;
		formApiKey = ''; // Don't pre-fill - user must re-enter
		formApiBase = profile.api_base || '';
		effort = profile.reasoning_effort ?? '';
		advanced =
			profile.advanced && Object.keys(profile.advanced).length
				? JSON.stringify(profile.advanced, null, 2)
				: '';
		valid = false;
		formStatus = profile.status;
		clearKey = false;
		inheritKey = false;
		confirmation = null;
		draftResult = '';
		showModal = true;
	}

	function closeModal() {
		editorGeneration++;
		formError = null;
		saving = false;
		showModal = false;
		editingProfile = null;
	}

	function resetResult() {
		draftVersion++;
		confirmation = null;
		draftResult = '';
	}
	async function handleSave(test = false, confirmed = false) {
		if (saving || !showModal || !valid) return;
		testingDraft = test;
		const version = draftVersion;
		const operation = editorGeneration;
		const isCurrent = () => !disposed && showModal && operation === editorGeneration;
		saving = true;
		formError = null;
		try {
			const draft = {
				model: formModel,
				api_key: formApiKey || (clearKey ? '' : undefined),
				api_base: formApiBase.trim(),
				status: formStatus,
				reasoning_effort: effort,
				disable_workers_ai_gemma_thinking:
					legacy || editingProfile?.disable_workers_ai_gemma_thinking ? legacy : undefined,
				advanced_json: advanced.trim() || '{}',
				inherit_key: inheritKey || undefined,
				reuse_from: confirmed ? confirmation?.from : undefined,
			};
			confirmation = null;
			draftResult = '';
			if (test) {
				const response = editingProfile
					? await llmProfiles.test(editingProfile.name, draft)
					: await llmProfiles.testDraft(draft);
				if (isCurrent() && version === draftVersion) draftResult = response.message;
				return;
			}
			if (editingProfile) {
				// Update existing
				await llmProfiles.update(editingProfile.name, {
					new_name: formName !== editingProfile.name ? formName : undefined,
					...draft,
				});
			} else {
				// Create new
				await llmProfiles.create({
					name: formName,
					...draft,
				});
			}
			if (!isCurrent()) return;
			// The mutation is complete. Close before refreshing so a failed list
			// request cannot invite a duplicate create.
			closeModal();
			await loadProfiles('Profile saved, but the list could not be refreshed: ');
		} catch (e) {
			if (isCurrent() && version === draftVersion) {
				if (e instanceof ApiError && e.status === 409 && e.message.includes('Confirm reuse')) {
					confirmation = {
						from: e.message.split(' endpoint from ')[1] ?? editingProfile?.destination,
						test,
						to: formApiBase,
						model: formModel,
					};
					return;
				}
				formError = e instanceof Error ? e.message : 'Failed to save profile';
				await tick();
				if (isCurrent()) formErrorElement?.focus();
			}
		} finally {
			if (isCurrent()) saving = false;
		}
	}

	async function handleDelete(name: string) {
		if (!confirm(`Delete profile "${name}"?`)) return;
		sectionError = null;
		try {
			await llmProfiles.delete(name);
			await loadProfiles();
		} catch (e) {
			sectionError = e instanceof Error ? e.message : 'Failed to delete profile';
		}
	}

	async function handleActivate(name: string) {
		sectionError = null;
		try {
			await llmProfiles.activate(name);
			await loadProfiles();
		} catch (e) {
			sectionError = e instanceof Error ? e.message : 'Failed to activate profile';
		}
	}

	async function handleTest(name: string) {
		if (disposed || testingProfile !== null) return;
		if (testTimeoutId) clearTimeout(testTimeoutId);
		testingProfile = name;
		testResult = null;
		try {
			const result = await llmProfiles.test(name);
			if (disposed) return;
			testResult = result;
			// Auto-clear after 5 seconds
			if (testTimeoutId) clearTimeout(testTimeoutId);
			testTimeoutId = setTimeout(() => {
				if (testResult?.message === result.message) testResult = null;
				testTimeoutId = null;
			}, 5000);
		} catch (e) {
			if (disposed) return;
			testResult = { success: false, message: e instanceof Error ? e.message : 'Test failed' };
		} finally {
			if (!disposed) testingProfile = null;
		}
	}

	function getStatusBadgeClass(status: ProfileStatus): string {
		switch (status) {
			case 'primary':
				return 'bg-success-500/20 text-success-400 border-success-500/30';
			case 'fallback':
				return 'bg-warning-500/20 text-warning-400 border-warning-500/30';
			default:
				return 'bg-neutral-700/50 text-neutral-400 border-neutral-600/50';
		}
	}
</script>

<section class="space-y-4 card">
	<div class="flex items-center justify-between">
		<h2 class="flex items-center gap-2 text-body-lg font-semibold text-neutral-100">
			<FlaskConical class="text-primary-400" size={20} strokeWidth={1.5} />
			AI Models
		</h2>
		<Button variant="ghost" size="sm" onclick={openCreateModal}>
			<Plus size={16} strokeWidth={2} />
			Add
		</Button>
	</div>

	{#if sectionError}
		<div
			role="alert"
			class="rounded-lg border border-error-500/30 bg-error-500/10 p-3 text-body-sm text-error-400"
		>
			{sectionError}
		</div>
	{/if}

	{#if testResult}
		<div
			class="rounded-lg border p-3 text-body-sm {testResult.success
				? 'border-success-500/30 bg-success-500/10 text-success-400'
				: 'border-error-500/30 bg-error-500/10 text-error-400'}"
		>
			{testResult.message}
		</div>
	{/if}

	{#if loading}
		<div class="flex items-center justify-center py-8">
			<div
				class="size-6 animate-spin rounded-full border-2 border-primary-500 border-t-transparent"
			></div>
		</div>
	{:else if profiles.length === 0}
		<div class="rounded-xl border border-neutral-700/50 bg-neutral-800/30 p-6 text-center">
			<p class="text-neutral-400">No AI models configured</p>
			<p class="mt-1 text-body-sm text-neutral-500">Add a model to enable AI features</p>
		</div>
	{:else}
		<div class="space-y-2">
			{#each profiles as profile (profile.name)}
				<div
					class="flex items-center gap-3 rounded-xl border border-neutral-700/50 bg-neutral-800/30 p-3"
				>
					<div class="min-w-0 flex-1">
						<div class="flex items-center gap-2">
							<span class="font-medium text-neutral-100">{profile.name}</span>
							<span
								class="rounded-full border px-2 py-0.5 text-caption capitalize {getStatusBadgeClass(
									profile.status
								)}"
							>
								{profile.status}
							</span>
						</div>
						<p class="mt-0.5 truncate text-body-sm text-neutral-400">{profile.model}</p>
						{#if profile.fallback_unavailable}
							<p class="text-caption text-warning-400">
								Fallback unavailable. Check the endpoint, key and model options.
							</p>
						{:else if profile.key_review_required}
							<p class="text-caption text-warning-400">
								Edit to verify the API destination after upgrade.
							</p>
						{/if}
						{#if profile.api_base}
							<p class="truncate text-caption text-neutral-500">{profile.api_base}</p>
						{/if}
					</div>
					<div class="flex items-center gap-1">
						{#if profile.status !== 'primary'}
							<button
								type="button"
								class="btn-icon-touch hover:text-success-400"
								title="Set as active profile"
								aria-label="Set as active profile"
								onclick={() => handleActivate(profile.name)}
							>
								<Check size={16} strokeWidth={2} />
							</button>
						{/if}
						<button
							type="button"
							class="btn-icon-touch hover:text-primary-400"
							title="Test connection"
							aria-label="Test connection"
							disabled={testingProfile !== null}
							onclick={() => handleTest(profile.name)}
						>
							{#if testingProfile === profile.name}
								<div
									class="size-4 animate-spin rounded-full border-2 border-primary-500 border-t-transparent"
								></div>
							{:else}
								<Zap size={16} strokeWidth={2} />
							{/if}
						</button>
						<button
							type="button"
							class="btn-icon-touch hover:text-neutral-100"
							title="Edit"
							aria-label="Edit profile"
							onclick={() => openEditModal(profile)}
						>
							<Pencil size={16} strokeWidth={2} />
						</button>
						<button
							type="button"
							class="btn-icon-touch hover:text-error-400"
							title="Delete"
							aria-label="Delete profile"
							onclick={() => handleDelete(profile.name)}
						>
							<Trash2 size={16} strokeWidth={2} />
						</button>
					</div>
				</div>
			{/each}
		</div>
	{/if}
</section>

<!-- Modal -->
<Modal
	bind:open={showModal}
	title={editingProfile ? 'Edit Profile' : 'New Profile'}
	onclose={closeModal}
>
	<form
		class="space-y-4"
		oninput={() => {
			draftVersion++;
			confirmation = null;
			draftResult = '';
		}}
		aria-describedby={formError ? 'profile-form-error' : undefined}
		onsubmit={(e) => {
			e.preventDefault();
			handleSave();
		}}
	>
		{#if formError}
			<div
				id="profile-form-error"
				bind:this={formErrorElement}
				role="alert"
				tabindex="-1"
				class="rounded-lg border border-error-500/30 bg-error-500/10 p-3 text-body-sm text-error-400"
			>
				{formError}
			</div>
		{/if}
		<div>
			<label for="profile-name" class="mb-1 block text-body-sm font-medium text-neutral-300">
				Name
			</label>
			<input
				id="profile-name"
				type="text"
				bind:value={formName}
				required
				placeholder="e.g., openai-prod"
				class="input-sm"
			/>
		</div>

		<div>
			<label for="profile-model" class="mb-1 block text-body-sm font-medium text-neutral-300">
				Model
			</label>
			<input
				id="profile-model"
				type="text"
				bind:value={formModel}
				required
				placeholder="e.g., gpt-4o, ollama/mistral"
				class="input-sm"
			/>
			<p class="mt-1 text-caption text-neutral-500">
				LiteLLM model format: gpt-4o, claude-3-opus, ollama/mistral
			</p>
		</div>

		<div>
			<label for="profile-api-key" class="mb-1 block text-body-sm font-medium text-neutral-300">
				API Key
			</label>
			<input
				id="profile-api-key"
				type="password"
				bind:value={formApiKey}
				oninput={() => {
					clearKey = false;
					inheritKey = false;
				}}
				placeholder={editingProfile?.has_api_key ? '••••••••' : 'sk-...'}
				class="input-sm"
			/>

			<label class="flex min-h-touch items-center gap-2 text-body-sm text-neutral-300">
				<input
					type="checkbox"
					bind:checked={clearKey}
					onchange={() => {
						formApiKey = '';
						inheritKey = false;
					}}
				/> Clear API key and disable inheritance
			</label>
			{#if editingProfile?.key_cleared || editingProfile?.has_api_key}
				<label class="flex min-h-touch items-center gap-2 text-body-sm">
					<input
						type="checkbox"
						bind:checked={inheritKey}
						onchange={() => {
							clearKey = false;
							formApiKey = '';
						}}
					/> Use inherited API key
				</label>
			{/if}
			{#if editingProfile && !clearKey && !inheritKey}<p class="text-caption text-neutral-400">
					{editingProfile.key_cleared
						? 'No saved key. Inheritance disabled.'
						: editingProfile.has_api_key
							? 'Leave blank to keep the saved key.'
							: 'Uses an inherited key when available.'}
				</p>{/if}
		</div>

		<div>
			<label for="profile-api-base" class="mb-1 block text-body-sm font-medium text-neutral-300">
				API Base URL <span class="text-neutral-500">(optional)</span>
			</label>
			<input
				id="profile-api-base"
				type="text"
				bind:value={formApiBase}
				placeholder="e.g., http://localhost:11434"
				class="input-sm"
			/>
		</div>

		{#if editingProfile?.key_review_required}
			<p role="alert" class="text-caption text-warning-400">
				The original destination of this saved key is unknown. Check the API base, then enter a new
				key or clear it. The saved key is blocked until you do.
			</p>
		{/if}
		{#if editingProfile?.invalid_destination}
			<p role="alert" class="text-caption text-warning-400">
				The saved destination is invalid and its URL was hidden. Check the model and API base, then
				enter a new key or clear the key to save.
			</p>
		{/if}
		{#if editingProfile?.invalid_options}<p role="alert" class="text-caption text-warning-400">
				Invalid stored options were hidden. Saving will replace them.
			</p>{/if}
		{#if legacy}<p class="text-caption text-neutral-300">
				This profile disables thinking for the original Gemma endpoint. <button
					type="button"
					class="min-h-touch text-primary-400"
					onclick={() => {
						keepLegacy = false;
						resetResult();
					}}
				>
					Remove legacy setting
				</button>
			</p>{/if}
		<InferenceOptions
			{legacy}
			role={formStatus}
			model={formModel}
			base={formApiBase}
			bind:effort
			bind:raw={advanced}
			bind:valid
			onedit={resetResult}
		/>
		<div>
			<label for="profile-status" class="mb-1 block text-body-sm font-medium text-neutral-300">
				Status
			</label>
			<select id="profile-status" bind:value={formStatus} class="input-sm">
				<option value="primary">Primary</option>
				<option value="fallback">Fallback</option>
				<option value="off">Off</option>
			</select>
			<p class="mt-1 text-caption text-neutral-500">
				{#if formStatus === 'primary'}
					Primary model used for all AI features
				{:else if formStatus === 'fallback'}
					Used automatically if the primary model fails
				{:else}
					Profile saved but not in use
				{/if}
			</p>
		</div>

		<p class="text-caption text-neutral-400">
			Active profiles process photos and chats for everyone using this Companion instance.
		</p>
		{#if draftResult}<p role="status" class="text-body-sm text-neutral-300">{draftResult}</p>{/if}
		{#if confirmation}
			<div
				role="alert"
				class="space-y-2 rounded-lg bg-warning-500/10 p-3 text-body-sm text-warning-400"
			>
				<p class="break-all">
					Reuse the API key from {confirmation.from ||
						editingProfile?.api_base ||
						editingProfile?.model} at {confirmation.to || confirmation.model}?
				</p>
				<div class="flex flex-wrap gap-2">
					<Button type="button" variant="ghost" onclick={() => (confirmation = null)}>
						Cancel
					</Button>
					<Button
						type="button"
						variant="secondary"
						onclick={() => {
							clearKey = true;
							inheritKey = false;
							formApiKey = '';
							confirmation = null;
						}}
					>
						Clear API key
					</Button>
					<Button type="button" onclick={() => handleSave(confirmation?.test, true)}>
						Continue
					</Button>
				</div>
			</div>
		{:else}
			<div class="flex gap-2 pt-2">
				<Button
					variant="secondary"
					type="button"
					disabled={saving || !valid || !formModel.trim()}
					onclick={() => handleSave(true)}
				>
					{saving && testingDraft ? 'Testing…' : 'Test'}
				</Button>
				<Button variant="ghost" full onclick={closeModal} type="button">Cancel</Button>
				<Button variant="primary" full type="submit" disabled={saving || !valid}>
					{saving && !testingDraft ? 'Saving...' : 'Save'}
				</Button>
			</div>
		{/if}
	</form>
</Modal>
