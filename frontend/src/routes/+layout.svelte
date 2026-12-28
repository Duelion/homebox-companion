<script lang="ts">
	import WifiOff from '@lucide/svelte/icons/wifi-off';
	import Download from '@lucide/svelte/icons/download';
	import CircleAlert from '@lucide/svelte/icons/circle-alert';
	import RefreshCw from '@lucide/svelte/icons/refresh-cw';
	import type { Snippet } from 'svelte';
	import '../app.css';
	import Toast from '#lib/components/Toast.svelte';
	import SessionExpiredModal from '#lib/components/SessionExpiredModal.svelte';
	import BottomNav from '#lib/components/BottomNav.svelte';
	import HeaderNav from '#lib/components/HeaderNav.svelte';
	import CollectionSelector from '#lib/components/CollectionSelector.svelte';
	import AppContainer from '#lib/components/AppContainer.svelte';
	import { authStore } from '#lib/stores/auth.svelte';
	import { collectionStore } from '#lib/stores/collection.svelte';
	import { uiStore, showToast } from '#lib/stores/ui.svelte';
	import { getVersion } from '#lib/api';
	import { startNavigationTransition } from '#lib/utils/viewTransition';

	import { initializeApp, retryConnection } from '#lib/services/bootstrap';
	import Button from '#lib/components/Button.svelte';
	import { onMount } from 'svelte';
	import { browser } from '$app/env';
	import { afterNavigate, onNavigate } from '$app/navigation';
	import { resolve } from '$app/paths';

	let { children }: { children: Snippet } = $props();

	// Derive reactive values from stores for template usage
	let isAuthenticated = $derived(authStore.isAuthenticated);
	let isOnline = $derived(uiStore.isOnline);
	let appVersion = $derived(uiStore.appVersion);
	let latestVersion = $derived(uiStore.latestVersion);
	let updateDismissed = $derived(uiStore.updateDismissed);

	// Track if we've already shown the update toast
	let updateToastId = $state<number | null>(null);

	// Show update toast when a new version is available
	$effect(() => {
		if (latestVersion && !updateDismissed && updateToastId === null && browser) {
			updateToastId = showToast(`Update available: v${latestVersion}`, 'update', 0, {
				persistent: true,
				action: {
					label: 'View release',
					href: 'https://github.com/Duelion/homebox-companion/releases/latest',
				},
			});
		}
	});

	// Monitor toasts to detect when the update toast is dismissed
	$effect(() => {
		if (updateToastId !== null && browser) {
			const toastExists = uiStore.toasts.some((t) => t.id === updateToastId);
			if (!toastExists) {
				// Update toast was dismissed
				uiStore.setUpdateDismissed(true);
				updateToastId = null;
			}
		}
	});

	// Event handlers (stable references for cleanup)
	function handleOnline() {
		uiStore.setOnline(true);
	}

	function handleOffline() {
		uiStore.setOnline(false);
	}

	// Scroll to top after each navigation
	// Note: afterNavigate is automatically cleaned up by SvelteKit when the component unmounts
	afterNavigate(() => {
		if (browser) {
			window.scrollTo({ top: 0, behavior: 'instant' });
		}
	});

	// Global page transitions (progressive enhancement)
	// Uses the native View Transitions API when available.
	onNavigate((navigation) => {
		if (!browser) return;
		// IMPORTANT: bind to `document` — some browsers throw if the method is called unbound
		// (e.g. "called on an object that does not implement interface Document").
		const startViewTransition = document.startViewTransition?.bind(document);
		if (!startViewTransition) return;

		// Wrap the navigation in a view transition.
		// SvelteKit will wait for the returned promise before completing the navigation.
		return startNavigationTransition(startViewTransition, navigation.complete);
	});

	// Fetch version on mount and register event listeners
	onMount(() => {
		let disposed = false;
		void initialize();
		return () => {
			disposed = true;
			window.removeEventListener('online', handleOnline);
			window.removeEventListener('offline', handleOffline);
			document.documentElement.classList.remove('vt-enabled');
		};
		async function initialize() {
			// Disable per-page "animate-in" when View Transitions are supported
			// (prevents double-animations on modern browsers; falls back cleanly elsewhere)
			if ('startViewTransition' in document) {
				document.documentElement.classList.add('vt-enabled');
			}

			await initializeApp();
			if (disposed) return;

			// Check online status and register listeners
			uiStore.setOnline(navigator.onLine);
			window.addEventListener('online', handleOnline);
			window.addEventListener('offline', handleOffline);

			// Fetch app version and check for updates
			try {
				const versionInfo = await getVersion();
				if (disposed) return;
				uiStore.setAppVersion(versionInfo.version);
				if (versionInfo.update_available && versionInfo.latest_version) {
					uiStore.setLatestVersion(versionInfo.latest_version);
				}
			} catch {
				if (!disposed) uiStore.setAppVersion('unknown');
			}
		}
	});
</script>

<div class="flex min-h-dvh flex-col bg-neutral-950">
	<!-- Header with safe area background - fixed to ensure consistent z-index with pull-to-refresh -->
	<!-- view-transition-name: header excludes this element from the root page transition, preventing jitter -->
	<div
		class="fixed inset-x-0 top-0 z-40 border-b border-neutral-700 glass"
		style="view-transition-name: header;"
	>
		<div class="pt-safe">
			<AppContainer class="flex h-14 items-center justify-center px-4 md:justify-between">
				<!-- Left: Logo and title -->
				<a
					href={resolve(isAuthenticated ? '/location' : '/')}
					class="flex items-center gap-2 overflow-visible font-semibold text-neutral-200"
				>
					<svg
						class="size-7 shrink-0 text-primary"
						fill="none"
						stroke="currentColor"
						viewBox="0 0 24 24"
						stroke-width="2"
					>
						<path
							d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"
						/>
						<polyline points="3.27 6.96 12 12.01 20.73 6.96" />
						<line x1="12" y1="22.08" x2="12" y2="12" />
					</svg>
					<span class="text-lg whitespace-nowrap">Homebox Companion</span>
				</a>

				<!-- Right: Navigation (desktop/tablet only) -->
				{#if isAuthenticated}
					<div class="hidden items-center gap-3 md:flex">
						<CollectionSelector />
						<HeaderNav />
					</div>
				{/if}
			</AppContainer>
		</div>
	</div>

	<!-- Spacer for fixed header -->
	<div class="h-14 shrink-0 pt-safe"></div>

	<!-- Mobile collection selector (below header, above content) -->
	{#if isAuthenticated && collectionStore.hasMultiple}
		<div class="flex justify-center border-b border-neutral-800 bg-neutral-950 px-4 py-2 md:hidden">
			<CollectionSelector />
		</div>
	{/if}

	<!-- Main content - add bottom padding when nav is visible -->
	<main class="flex-1">
		<AppContainer class="px-4 py-6 {isAuthenticated ? 'pb-24 md:pb-6' : ''}">
			{#if authStore.phase === 'initializing' || authStore.phase === 'connecting'}
				<div class="flex min-h-64 items-center justify-center text-neutral-300">
					Connecting to Homebox…
				</div>
			{:else if authStore.phase === 'connection_error'}
				<div
					class="mx-auto max-w-lg rounded-xl border border-error-500/30 bg-error-500/10 p-6 text-neutral-100"
				>
					<div class="mb-3 flex items-center gap-2 font-semibold">
						<CircleAlert class="text-error-500" size={20} />Homebox connection failed
					</div>
					<p class="mb-5 text-body-sm text-neutral-300">{authStore.connectionError}</p>
					<Button onclick={() => retryConnection()}><RefreshCw size={18} />Retry</Button>
				</div>
			{:else}
				{@render children()}
			{/if}
		</AppContainer>
	</main>

	<!-- Offline banner - positioned above bottom nav when authenticated -->
	{#if !isOnline}
		<div
			class="fixed inset-x-0 z-40 flex items-center justify-center gap-2 border-t border-warning/30 bg-warning/20 px-4 py-3 text-body-sm text-warning-500 {isAuthenticated
				? 'bottom-nav-offset'
				: 'bottom-0'}"
		>
			<WifiOff size={16} strokeWidth={2} />
			<span>You're offline. Some features may not work.</span>
		</div>
	{/if}

	<!-- Footer with version - only shown on login page (not authenticated) -->
	{#if !isAuthenticated}
		<footer
			class="sticky bottom-0 mt-auto flex items-center justify-center gap-3 bg-neutral-950 py-3 text-center text-caption text-neutral-500"
		>
			{#if appVersion}
				<span>v{appVersion}</span>
			{/if}
			{#if latestVersion}
				<a
					href="https://github.com/Duelion/homebox-companion/releases/latest"
					target="_blank"
					rel="noopener noreferrer"
					class="inline-flex items-center gap-1 rounded-full bg-warning-500/20 px-2 py-0.5 text-caption text-warning-300 transition-colors hover:bg-warning-500/30"
					title="Click to view release"
				>
					<Download size={12} strokeWidth={2} />
					<span>v{latestVersion}</span>
				</a>
			{/if}
			<a
				href="https://github.com/Duelion/homebox-companion"
				target="_blank"
				rel="noopener noreferrer"
				class="inline-flex items-center gap-1 transition-colors hover:text-neutral-400"
				title="Star on GitHub"
			>
				<svg class="size-3.5" fill="currentColor" viewBox="0 0 16 16">
					<path
						d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"
					/>
				</svg>
				<span>Star</span>
				<svg class="size-3" fill="currentColor" viewBox="0 0 16 16">
					<path
						d="M8 .25a.75.75 0 0 1 .673.418l1.882 3.815 4.21.612a.75.75 0 0 1 .416 1.279l-3.046 2.97.719 4.192a.75.75 0 0 1-1.088.791L8 12.347l-3.766 1.98a.75.75 0 0 1-1.088-.79l.72-4.194L.818 6.374a.75.75 0 0 1 .416-1.28l4.21-.611L7.327.668A.75.75 0 0 1 8 .25Z"
					/>
				</svg>
			</a>
		</footer>
	{/if}

	<!-- Bottom Navigation - only when authenticated -->
	{#if isAuthenticated}
		<BottomNav />
	{/if}

	<!-- Toast notifications -->
	<Toast />

	<!-- Session expired re-auth modal -->
	{#if authStore.isLegacy}<SessionExpiredModal />{/if}
</div>
