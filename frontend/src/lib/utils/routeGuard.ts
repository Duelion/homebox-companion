/**
 * Centralized route guards for authentication and workflow state
 *
 * This module provides a single place to define navigation guards,
 * ensuring consistent access control across all protected pages.
 */

import { goto } from '$app/navigation';
import { authStore } from '#lib/stores/auth.svelte';
import { scanWorkflow } from '#lib/workflows/scan.svelte';
import { resolve } from '$app/paths';
import type { ScanStatus } from '#lib/types';

/**
 * Route requirements configuration
 */
export interface RouteRequirements {
	/** Require authentication (default: true) */
	auth?: boolean;
	/** Require a location to be selected */
	requireLocation?: boolean;
	/** Require specific workflow status(es) - if not met, redirects based on current status */
	allowedStatuses?: ScanStatus[];
}

/**
 * Result of a route guard check
 */
export interface GuardResult {
	/** Whether access is allowed */
	allowed: boolean;
	/** Redirect path when navigation is needed; null also preserves the route during auth recovery. */
	redirectTo: '/' | (typeof STATUS_TO_ROUTE)[ScanStatus] | null;
}

/**
 * Map of workflow status to the appropriate page
 */
const STATUS_TO_ROUTE = {
	idle: '/location',
	location: '/location',
	capturing: '/capture',
	analyzing: '/capture',
	partial_analysis: '/capture',
	reviewing: '/review',
	confirming: '/summary',
	submitting: '/summary',
	complete: '/success',
} as const satisfies Record<ScanStatus, string>;

/**
 * Check route requirements and return whether access is allowed
 *
 * @param requirements - The requirements for the route
 * @returns GuardResult indicating if access is allowed and where to redirect if not
 */
export function checkRouteAccess(requirements: RouteRequirements): GuardResult {
	const { auth = true, requireLocation = false, allowedStatuses } = requirements;

	// Check authentication
	if (auth && !authStore.isAuthenticated) {
		// Keep the current route while startup or session recovery is in progress.
		// A page's pending onMount may resume after the connection error hides it.
		return { allowed: false, redirectTo: authStore.phase === 'signed_out' ? '/' : null };
	}

	const workflow = scanWorkflow;

	// Check location requirement
	if (requireLocation && !workflow.state.locationId) {
		return { allowed: false, redirectTo: '/location' };
	}

	// Check workflow status requirements
	if (allowedStatuses && allowedStatuses.length > 0) {
		const currentStatus = workflow.state.status;
		if (!allowedStatuses.includes(currentStatus)) {
			// Redirect to the appropriate page for current status
			const redirectTo = STATUS_TO_ROUTE[currentStatus];
			return { allowed: false, redirectTo };
		}
	}

	return { allowed: true, redirectTo: null };
}

/**
 * Apply route guard and redirect if necessary
 *
 * Call this in onMount to protect a page. Returns true if access is allowed,
 * false when access is denied, including while authentication is being recovered.
 *
 * @param requirements - The requirements for the route
 * @returns true if access is allowed, false otherwise
 *
 * @example
 * ```ts
 * onMount(() => {
 *   if (!applyRouteGuard({ requireLocation: true, allowedStatuses: ['capturing', 'analyzing'] })) {
 *     return;
 *   }
 *   // ... rest of onMount logic
 * });
 * ```
 */
export function applyRouteGuard(requirements: RouteRequirements): boolean {
	const result = checkRouteAccess(requirements);

	if (!result.allowed) {
		if (result.redirectTo) void goto(resolve(result.redirectTo), { replaceState: true });
		return false;
	}

	return true;
}

/**
 * Pre-configured guards for common page types
 */
export const routeGuards = {
	/**
	 * Guard for the location selection page
	 * - Requires authentication
	 * - If workflow is in capturing/analyzing/partial_analysis, redirect to capture
	 */
	location: (): boolean => {
		const result = checkRouteAccess({ auth: true });
		if (!result.allowed) {
			if (result.redirectTo) void goto(resolve(result.redirectTo), { replaceState: true });
			return false;
		}

		// If workflow already has a location and is in an active state, redirect appropriately
		const workflow = scanWorkflow;
		if (workflow.state.locationId) {
			const status = workflow.state.status;
			// Block navigation to /location during any active workflow phase
			if (status === 'capturing' || status === 'analyzing' || status === 'partial_analysis') {
				void goto(resolve('/capture'), { replaceState: true });
				return false;
			}
			if (status === 'reviewing') {
				void goto(resolve('/review'), { replaceState: true });
				return false;
			}
			if (status === 'confirming' || status === 'submitting') {
				void goto(resolve('/summary'), { replaceState: true });
				return false;
			}
			if (status === 'complete') {
				void goto(resolve('/success'), { replaceState: true });
				return false;
			}
		}

		return true;
	},

	/**
	 * Guard for the capture page
	 * - Requires authentication
	 * - Requires location to be selected
	 * - An existing review remains available as a read-only source-photo preview
	 */
	capture: (): boolean => {
		const result = checkRouteAccess({
			auth: true,
			requireLocation: true,
		});

		if (!result.allowed) {
			if (result.redirectTo) void goto(resolve(result.redirectTo), { replaceState: true });
			return false;
		}

		return true;
	},

	/**
	 * Guard for the review page
	 * - Requires authentication
	 * - Requires location to be selected
	 * - Must be in reviewing status
	 */
	review: (): boolean => {
		const result = checkRouteAccess({
			auth: true,
			requireLocation: true,
			allowedStatuses: ['reviewing'],
		});

		if (!result.allowed) {
			if (result.redirectTo) void goto(resolve(result.redirectTo), { replaceState: true });
			return false;
		}

		return true;
	},

	/**
	 * Guard for the summary page
	 * - Requires authentication
	 * - Requires location to be selected
	 * - Must be in confirming or submitting status
	 */
	summary: (): boolean => {
		const result = checkRouteAccess({
			auth: true,
			requireLocation: true,
			allowedStatuses: ['confirming', 'submitting'],
		});

		if (!result.allowed) {
			if (result.redirectTo) void goto(resolve(result.redirectTo), { replaceState: true });
			return false;
		}

		return true;
	},

	/**
	 * Only show results for a batch with confirmed creations.
	 */
	success: (): boolean => {
		if (!applyRouteGuard({ auth: true })) return false;
		if (scanWorkflow.submissionResult?.itemCount) return true;
		const target = STATUS_TO_ROUTE[scanWorkflow.state.status];
		void goto(resolve(target === '/success' ? '/location' : target), { replaceState: true });
		return false;
	},
} as const;
