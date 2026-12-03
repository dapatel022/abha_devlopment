/**
 * React's root options (web review r1, SEC-5): React 19 writes every error an error boundary catches to the console by
 * default. The app sends no error reports and logs nothing (Global Constraints); a crash shows our own page
 * (ui/RouteError.tsx), so these handlers do nothing.
 */
const silent = (): void => undefined;

export const ROOT_OPTIONS = { onCaughtError: silent, onUncaughtError: silent, onRecoverableError: silent } as const;
