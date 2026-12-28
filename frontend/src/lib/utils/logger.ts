/**
 * Structured frontend logger with single log level control.
 *
 * ## Log Level Control
 *
 * **HBC_LOG_LEVEL** (synced from backend via setLogLevel):
 * Controls which logs are stored in the ring buffer AND shown in console.
 * Logs below this level are completely ignored.
 *
 * Example: If HBC_LOG_LEVEL=DEBUG:
 * - DEBUG logs are stored in the ring buffer (viewable in Settings)
 * - DEBUG logs are shown in browser console
 *
 * Example: If HBC_LOG_LEVEL=INFO:
 * - DEBUG logs are completely ignored (not buffered, not shown)
 *
 * Logs are stored in a ring buffer (500 entries) for viewing in Settings.
 * Log level is synced from backend config at app startup.
 */

type LogLevel = 'TRACE' | 'DEBUG' | 'INFO' | 'SUCCESS' | 'WARNING' | 'ERROR' | 'CRITICAL';

/**
 * Log entry stored in the ring buffer.
 */
export interface LogEntry {
	timestamp: string; // ISO 8601
	level: LogLevel;
	module: string; // Logger prefix
	message: string;
	error?: string; // Safe error category and status
}

/**
 * Loguru-compatible log levels with numeric values.
 */
const LOG_LEVELS = {
	TRACE: 5,
	DEBUG: 10,
	INFO: 20,
	SUCCESS: 25,
	WARNING: 30,
	ERROR: 40,
	CRITICAL: 50,
} as const;

/**
 * Ring buffer for storing recent logs.
 */
const LOG_BUFFER_SIZE = 500;
/** Batch cleanup threshold - clean up 50 entries at once to avoid O(n) shift on every add */
const LOG_BUFFER_CLEANUP_BATCH = 50;
const logBuffer: LogEntry[] = [];

/**
 * Current log level threshold (synced from backend config).
 */
let currentLogLevel: (typeof LOG_LEVELS)[keyof typeof LOG_LEVELS] = LOG_LEVELS.INFO;

interface LoggerOptions {
	/** Prefix for all log messages from this logger */
	prefix: string;
}

/**
 * Add a log entry to the ring buffer.
 * Uses batch cleanup to avoid O(n) shift on every entry.
 */
function addToBuffer(entry: LogEntry): void {
	logBuffer.push(entry);
	// Batch cleanup to avoid frequent O(n) shifts
	if (logBuffer.length > LOG_BUFFER_SIZE + LOG_BUFFER_CLEANUP_BATCH) {
		logBuffer.splice(0, LOG_BUFFER_CLEANUP_BATCH);
	}
}

/**
 * Get all logs from the buffer.
 */
export function getLogBuffer(): readonly LogEntry[] {
	return [...logBuffer];
}

/**
 * Clear all logs from the buffer.
 */
export function clearLogBuffer(): void {
	logBuffer.length = 0;
}

/**
 * Export logs as JSON string for download.
 */
export function exportLogs(): string {
	return JSON.stringify(logBuffer, null, 2);
}

/**
 * Set the log level threshold from backend config.
 * Warns if an invalid level is provided.
 */
export function setLogLevel(level: string): void {
	const normalized = level.toUpperCase() as keyof typeof LOG_LEVELS;
	if (normalized in LOG_LEVELS) {
		currentLogLevel = LOG_LEVELS[normalized];
	} else {
		console.warn('[Logger] Unknown log level, keeping current level');
	}
}

/**
 * Check if a log level should be output based on current threshold.
 */
function shouldLog(level: LogLevel): boolean {
	return LOG_LEVELS[level] >= currentLogLevel;
}

// Only the operation label and numeric metrics belong in browser diagnostics.
function safeLabel(text: string): string {
	if (
		/(?:https?:\/\/|blob:|data:image\/|\bbearer\s|(?:password|api[_ -]?key|token|authorization|cookie|idempotency[_-]key|x-hbc-transfer|secret)["']?\s*[:=]|\b(?:sk-|hb_|hf_)[\w-]{8,})/i.test(
			text
		)
	)
		return '[redacted]';
	return text.slice(0, 500);
}

function errorSummary(error: Error): string {
	const category = [
		'ApiError',
		'NetworkError',
		'AbortError',
		'TypeError',
		'TimeoutError',
		'SyntaxError',
	].includes(error.name)
		? error.name
		: 'Error';
	const status =
		'status' in error && typeof error.status === 'number' ? ' HTTP ' + error.status : '';
	const id =
		'requestId' in error &&
		typeof error.requestId === 'string' &&
		/^[\w.-]{1,64}$/.test(error.requestId)
			? ' request ' + safeLabel(error.requestId)
			: '';
	return category + status + id;
}

/**
 * Create a namespaced logger instance.
 *
 * @example
 * const log = createLogger({ prefix: 'ScanWorkflow' });
 * log.debug('Starting analysis'); // Only logs if level >= DEBUG
 * log.error('Failed:', error);    // Always logs
 */
export function createLogger(options: LoggerOptions) {
	const prefix = safeLabel(options.prefix);
	const tag = `[${prefix}]`;

	/**
	 * Helper to format and log a message.
	 */
	function logMessage(level: LogLevel, ...args: unknown[]): void {
		// Check if this level should be logged FIRST (before expensive processing)
		if (!shouldLog(level)) {
			return;
		}

		const label = typeof args[0] === 'string' ? safeLabel(args[0]) : 'Application event';
		const metrics = args
			.slice(1)
			.filter((value) => typeof value === 'number' || typeof value === 'boolean');
		const message = [label, ...metrics].join(' ');
		const error = args.find((value) => value instanceof Error);
		const errorStr = error ? errorSummary(error) : undefined;
		const timestamp = new Date().toISOString();

		// Add to ring buffer
		addToBuffer({
			timestamp,
			level,
			module: prefix,
			message,
			error: errorStr,
		});

		// Output to console (single log level controls both buffer and console)
		switch (level) {
			case 'TRACE':
			case 'DEBUG':
				// Use console.debug to allow filtering in browser DevTools
				console.debug(tag, message, ...(errorStr ? [errorStr] : []));
				break;
			case 'INFO':
			case 'SUCCESS':
				console.info(tag, message, ...(errorStr ? [errorStr] : []));
				break;
			case 'WARNING':
				console.warn(tag, message, ...(errorStr ? [errorStr] : []));
				break;
			case 'ERROR':
			case 'CRITICAL':
				console.error(tag, message, ...(errorStr ? [errorStr] : []));
				break;
		}
	}

	return {
		/**
		 * Trace-level log - most verbose, for fine-grained debugging.
		 */
		trace: (...args: unknown[]): void => {
			logMessage('TRACE', ...args);
		},

		/**
		 * Debug-level log - verbose operational logs for development.
		 */
		debug: (...args: unknown[]): void => {
			logMessage('DEBUG', ...args);
		},

		/**
		 * Info-level log - significant events and state changes.
		 */
		info: (...args: unknown[]): void => {
			logMessage('INFO', ...args);
		},

		/**
		 * Success-level log - successful operations.
		 */
		success: (...args: unknown[]): void => {
			logMessage('SUCCESS', ...args);
		},

		/**
		 * Warning-level log - recoverable issues or deprecated usage.
		 */
		warn: (...args: unknown[]): void => {
			logMessage('WARNING', ...args);
		},

		/**
		 * Error-level log - errors that need attention.
		 */
		error: (...args: unknown[]): void => {
			logMessage('ERROR', ...args);
		},

		/**
		 * Critical-level log - critical failures.
		 */
		critical: (...args: unknown[]): void => {
			logMessage('CRITICAL', ...args);
		},
	};
}

/**
 * Pre-configured loggers for common modules.
 * Import these directly for convenience.
 */
export const apiLogger = createLogger({ prefix: 'API' });
export const workflowLogger = createLogger({ prefix: 'ScanWorkflow' });
export const settingsLogger = createLogger({ prefix: 'Settings' });
export const authLogger = createLogger({ prefix: 'Auth' });
export const qrLogger = createLogger({ prefix: 'QRScanner' });
export const chatLogger = createLogger({ prefix: 'Chat' });
