/**
 * Session Persistence Service
 *
 * Provides IndexedDB-based persistence for scan workflow sessions.
 * Enables crash recovery by storing workflow state that survives page reloads.
 *
 * Key design decisions:
 * - Uses IndexedDB (via idb library) for storage > 5MB limit of localStorage
 * - One session per verified Homebox identity and collection
 * - TTL-based cleanup: expired sessions are removed when accessed after 7 days
 * - Storage operations are called by the workflow's autosave and explicit checkpoints
 */

import { browser } from '$app/env';
import { openDB, type IDBPDatabase, type IDBPObjectStore } from 'idb';
import type { StoredSession } from './serialize';
import { createLogger } from '#lib/utils/logger';
import { authStore } from '#lib/stores/auth.svelte';
import { collectionStore } from '#lib/stores/collection.svelte';

const log = createLogger({ prefix: 'SessionPersistence' });

// =============================================================================
// CONSTANTS
// =============================================================================

const DB_NAME = 'hbc-scan-recovery';
const DB_VERSION = 2;
const STORE_NAME = 'sessions';

export interface SessionScope {
	contextId: string;
	groupId: string;
}

export function captureSessionScope(): SessionScope | null {
	// Reconnection must reconcile old in-memory work before a new scope can persist it.
	if (
		authStore.phase === 'initializing' ||
		authStore.phase === 'connecting' ||
		authStore.phase === 'connection_error' ||
		!collectionStore.ready
	) {
		return null;
	}
	const context = authStore.contextId;
	const group = collectionStore.selectedId;
	return context && group ? { contextId: context, groupId: group } : null;
}

function sessionKey(scope: SessionScope): string {
	return `${scope.contextId}:${scope.groupId}`;
}

// Array keys cannot collide with the existing context:collection string keys.
// The first submitting draft includes all photos. Later checkpoints only change row outcomes.
export type Checkpoint = Pick<StoredSession, 'id' | 'updatedAt' | 'submission' | 'status'>;
const checkpointKey = (key: string) => ['submission', key];

async function readSession(
	store: Pick<IDBPObjectStore, 'get'>,
	key: string
): Promise<StoredSession | undefined> {
	const session: StoredSession | undefined = await store.get(key);
	if (session?.status === 'submitting') {
		const progress: Checkpoint | undefined = await store.get(checkpointKey(key));
		if (progress?.id === session.id && progress.updatedAt > session.updatedAt) {
			session.updatedAt = progress.updatedAt;
			session.submission = progress.submission;
		}
	}
	return session;
}

/** Session TTL in milliseconds (7 days) */
const SESSION_TTL_MS = 7 * 24 * 60 * 60 * 1000;

/**
 * Check if a session has exceeded its TTL.
 * @param session - The session to check
 * @returns true if expired, false otherwise
 */
function isSessionExpired(session: StoredSession): boolean {
	const age = Date.now() - session.createdAt;
	return age > SESSION_TTL_MS;
}

// =============================================================================
// DATABASE INITIALIZATION
// =============================================================================

let dbPromise: Promise<IDBPDatabase> | null = null;

/**
 * Get or create the IndexedDB database connection.
 * Uses lazy initialization pattern.
 */
function getDb(): Promise<IDBPDatabase> {
	if (!browser) {
		return Promise.reject(new Error('IndexedDB not available in SSR'));
	}

	if (!dbPromise) {
		dbPromise = openDB(DB_NAME, DB_VERSION, {
			upgrade(db, oldVersion) {
				log.info(`Upgrading database from version ${oldVersion} to ${DB_VERSION}`);
				// Keep context-free records quarantined under their old key.
				if (!db.objectStoreNames.contains(STORE_NAME)) db.createObjectStore(STORE_NAME);
			},
			blocked() {
				log.warn('Database upgrade blocked by another tab');
			},
			blocking() {
				log.warn('This tab is blocking a database upgrade');
			},
		});
	}

	return dbPromise;
}

// =============================================================================
// SESSION SUMMARY (for recovery UI)
// =============================================================================

export interface SessionSummary {
	id: string;
	updatedAt: number;
	/** Age of session in human-readable format (e.g., "2 hours ago") */
	ageText: string;
	/** Number of captured images */
	imageCount: number;
	/** Location name if set */
	locationName: string | null;
	/** Current workflow status */
	status: string;
	/** Number of confirmed items (if in review/confirm stage) */
	confirmedCount: number;
}

/**
 * Format a timestamp as a human-readable relative time.
 */
function formatAge(timestamp: number): string {
	const now = Date.now();
	const diffMs = now - timestamp;
	const diffMins = Math.floor(diffMs / (1000 * 60));
	const diffHours = Math.floor(diffMs / (1000 * 60 * 60));
	const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24));

	if (diffMins < 1) return 'just now';
	if (diffMins < 60) return `${diffMins} minute${diffMins === 1 ? '' : 's'} ago`;
	if (diffHours < 24) return `${diffHours} hour${diffHours === 1 ? '' : 's'} ago`;
	return `${diffDays} day${diffDays === 1 ? '' : 's'} ago`;
}

// =============================================================================
// PUBLIC API
// =============================================================================

/**
 * Check if there's a recoverable session available.
 */
export async function hasRecoverableSession(scope = captureSessionScope()): Promise<boolean> {
	if (!browser) return false;
	if (!scope) return false;

	try {
		const db = await getDb();
		const key = sessionKey(scope);
		const session = await readSession(db.transaction(STORE_NAME).store, key);

		if (!session) return false;

		// Check TTL expiration
		if (isSessionExpired(session)) {
			log.info('Session expired (TTL), clearing');
			await clear(scope, session);
			return false;
		}

		// Don't recover complete or idle sessions
		if (session.status === 'complete' || session.status === 'idle') {
			log.debug('Session in terminal state, not recoverable');
			return false;
		}

		// Must have some meaningful state to recover
		const hasImages = session.images && session.images.length > 0;
		const hasItems =
			(session.detectedItems && session.detectedItems.length > 0) ||
			(session.confirmedItems && session.confirmedItems.length > 0);

		return hasImages || hasItems;
	} catch (error) {
		log.warn('Error checking for recoverable session:', error);
		return false;
	}
}

/**
 * Get a summary of the stored session for the recovery UI.
 */
export async function getSessionSummary(
	scope = captureSessionScope()
): Promise<SessionSummary | null> {
	if (!browser) return null;
	if (!scope) return null;

	try {
		const db = await getDb();
		const key = sessionKey(scope);
		const session = await readSession(db.transaction(STORE_NAME).store, key);

		if (!session) return null;

		return {
			id: session.id,
			updatedAt: session.updatedAt,
			ageText: formatAge(session.updatedAt),
			imageCount: session.images?.length ?? 0,
			locationName: session.locationName,
			status: session.status,
			confirmedCount: session.confirmedItems?.length ?? 0,
		};
	} catch (error) {
		log.warn('Error getting session summary:', error);
		return null;
	}
}

/**
 * Load the stored session.
 * Returns null if no session exists, session is expired, or data is corrupted.
 */
export async function load(scope = captureSessionScope()): Promise<StoredSession | null> {
	if (!browser) return null;
	if (!scope) return null;

	try {
		const db = await getDb();
		const key = sessionKey(scope);
		const session = await readSession(db.transaction(STORE_NAME).store, key);

		if (!session) {
			log.debug('No stored session found');
			return null;
		}

		// Check TTL expiration
		if (isSessionExpired(session)) {
			const ageDays = Math.floor((Date.now() - session.createdAt) / (1000 * 60 * 60 * 24));
			log.info(`Session expired (${ageDays} days old), clearing`);
			await clear(scope, session);
			return null;
		}

		// Basic validation
		if (!session.id || typeof session.status !== 'string') {
			log.warn('Session data appears corrupted, clearing');
			await clear(scope, session);
			return null;
		}

		log.info(`Loaded session: status=${session.status}, images=${session.images?.length ?? 0}`);
		return session;
	} catch (error) {
		log.error('Error loading session:', error);
		// A failed read is not evidence that a stored draft is corrupt.
		return null;
	}
}

/**
 * Save the current session state.
 * Compare and replace in a single transaction so a stale tab cannot reopen a completed scan.
 */
export async function save(
	session: StoredSession | Checkpoint,
	scope: SessionScope,
	expected: number | null
): Promise<boolean> {
	if (!browser) {
		return false;
	}
	if (!scope) {
		log.warn('Refusing to persist a scan without a verified context and collection');
		return false;
	}

	try {
		const db = await getDb();
		const key = sessionKey(scope);

		const tx = db.transaction(STORE_NAME, 'readwrite');
		if (!('images' in session)) {
			const progress: Checkpoint | undefined = await tx.store.get(checkpointKey(key));
			if (
				!progress ||
				progress.id !== session.id ||
				progress.updatedAt !== expected ||
				!(await tx.store.count(key))
			)
				return false;
			session.updatedAt = Math.max(Date.now(), expected + 1);
			await tx.store.put(session, checkpointKey(key));
			await tx.done;
			return true;
		}
		const current = await readSession(tx.store, key);
		if (
			expected === null
				? current &&
					!isSessionExpired(current) &&
					(current.images?.length ||
						current.detectedItems?.length ||
						current.confirmedItems?.length)
				: current?.id !== session.id || current.updatedAt !== expected
		) {
			await tx.done;
			return false;
		}
		session.updatedAt = Math.max(Date.now(), (expected ?? 0) + 1);
		await tx.store.put(session, key);
		if (session.status === 'submitting') {
			const { id, updatedAt, status, submission } = session;
			await tx.store.put({ id, updatedAt, status, submission }, checkpointKey(key));
		} else if (current?.status === 'submitting') await tx.store.delete(checkpointKey(key));
		await tx.done;
		log.debug(`Saved session: status=${session.status}, images=${session.images?.length ?? 0}`);
		return true;
	} catch (error) {
		log.error('Session save failed', error);
		// Don't throw - persistence failures shouldn't break the workflow
		return false;
	}
}

/**
 * Clear the stored session.
 * Called on successful submission, logout, "start fresh", etc.
 */
export async function clear(
	scope: SessionScope,
	expected: Pick<StoredSession, 'id' | 'updatedAt'>
): Promise<boolean> {
	if (!browser) return false;
	try {
		const db = await getDb();
		const tx = db.transaction(STORE_NAME, 'readwrite');
		const key = sessionKey(scope);
		const current = await readSession(tx.store, key);
		if (!current) return true;
		if (current.id !== expected.id || current.updatedAt !== expected.updatedAt) return false;
		await tx.store.delete(key);
		await tx.store.delete(checkpointKey(key));
		await tx.done;
		return true;
	} catch (error) {
		log.warn('Error clearing session:', error);
		return false;
	}
}
