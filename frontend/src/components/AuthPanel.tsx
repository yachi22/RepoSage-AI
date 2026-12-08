import { FormEvent, useState } from "react";

import {
  loginAccount,
  logoutAccount,
  registerAccount,
} from "../api/client";
import type { UserProfile } from "../types/api";

interface AuthPanelProps {
  user: UserProfile | null;
  sessionNotice: string | null;
  onAuthenticated: (user: UserProfile) => void;
  onLoggedOut: () => void;
}

export function AuthPanel({
  user,
  sessionNotice,
  onAuthenticated,
  onLoggedOut,
}: AuthPanelProps) {
  const [openForm, setOpenForm] = useState(false);
  const [mode, setMode] = useState<"login" | "register">("login");
  const [identifier, setIdentifier] = useState("");
  const [email, setEmail] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setIsSubmitting(true);
    setError(null);
    try {
      const tokens =
        mode === "login"
          ? await loginAccount({ identifier: identifier.trim(), password })
          : await registerAccount({
              email: email.trim(),
              username: username.trim(),
              password,
            });
      setPassword("");
      setOpenForm(false);
      onAuthenticated(tokens.user);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleLogout() {
    await logoutAccount();
    onLoggedOut();
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        {user ? (
          <>
            <span className="rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-emerald-200">
              Signed in as <strong className="font-semibold">{user.username}</strong>
            </span>
            <button
              type="button"
              onClick={() => void handleLogout()}
              className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-200 hover:border-slate-500"
            >
              Sign Out
            </button>
          </>
        ) : (
          <button
            type="button"
            onClick={() => {
              setOpenForm((prev) => !prev);
              setError(null);
            }}
            className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 font-medium text-slate-200 hover:border-slate-500"
          >
            {openForm ? "Close Auth" : "Sign In / Register"}
          </button>
        )}
      </div>

      {sessionNotice && (
        <div
          role="alert"
          className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
        >
          {sessionNotice}
        </div>
      )}

      {!user && openForm && (
        <form
          onSubmit={(e) => void handleSubmit(e)}
          className="mt-2 space-y-2.5 rounded-xl border border-slate-800 bg-slate-900/90 p-4 text-xs"
        >
          <div className="flex items-center justify-between">
            <span className="font-semibold text-white">
              {mode === "login" ? "Sign In" : "Create Account"}
            </span>
            <button
              type="button"
              onClick={() => {
                setMode((m) => (m === "login" ? "register" : "login"));
                setError(null);
              }}
              className="text-indigo-300 hover:text-indigo-200"
            >
              {mode === "login" ? "Need an account? Register" : "Already have an account? Sign In"}
            </button>
          </div>

          {error && (
            <p role="alert" className="rounded border border-rose-500/30 bg-rose-500/10 p-2 text-rose-200">
              {error}
            </p>
          )}

          {mode === "login" ? (
            <input
              type="text"
              aria-label="Username or email"
              required
              value={identifier}
              onChange={(e) => setIdentifier(e.target.value)}
              placeholder="Username or email"
              className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 placeholder-slate-500"
            />
          ) : (
            <div className="grid gap-2 sm:grid-cols-2">
              <input
                type="email"
                aria-label="Email address"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
                className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 placeholder-slate-500"
              />
              <input
                type="text"
                aria-label="Username"
                required
                minLength={3}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="Username (min 3 chars)"
                className="rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 placeholder-slate-500"
              />
            </div>
          )}

          <input
            type="password"
            aria-label="Password"
            required
            minLength={8}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="Password (min 8 chars)"
            className="w-full rounded border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 placeholder-slate-500"
          />

          <button
            type="submit"
            disabled={isSubmitting}
            className="w-full rounded bg-indigo-600 py-2 font-medium text-white hover:bg-indigo-500 disabled:opacity-60"
          >
            {isSubmitting
              ? "Submitting..."
              : mode === "login"
                ? "Sign In"
                : "Register"}
          </button>
        </form>
      )}
    </div>
  );
}
