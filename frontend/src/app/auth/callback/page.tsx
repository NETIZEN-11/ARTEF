"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { AlertCircle, Loader2 } from "lucide-react";
import { api, handleApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";

function OIDCCallback() {
  const params = useSearchParams();
  const router = useRouter();
  const { setTokens, fetchUser } = useAuth();
  const [error, setError] = useState("");
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const code = params.get("code");
    const state = params.get("state");
    const providerError = params.get("error_description") || params.get("error");
    window.history.replaceState({}, "", window.location.pathname);

    if (providerError || !code || !state) {
      setError(providerError || "The identity provider returned an incomplete response.");
      return;
    }

    void api
      .post(
        "/auth/oidc/callback",
        { code, state },
        { headers: { "X-Refresh-Token-Cookie": "true" } }
      )
      .then(async ({ data }) => {
        setTokens(data.access_token);
        await fetchUser();
        router.replace("/dashboard");
      })
      .catch((reason) => setError(handleApiError(reason)));
  }, [fetchUser, params, router, setTokens]);

  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <div className="w-full max-w-md rounded-xl border bg-card p-8 text-center shadow-sm">
        {error ? (
          <>
            <AlertCircle className="mx-auto mb-4 h-8 w-8 text-destructive" />
            <h1 className="text-xl font-semibold">Sign-in failed</h1>
            <p className="mt-2 text-sm text-muted-foreground">{error}</p>
            <a className="mt-6 inline-block text-sm text-primary underline" href="/login">
              Return to sign in
            </a>
          </>
        ) : (
          <>
            <Loader2 className="mx-auto mb-4 h-8 w-8 animate-spin text-primary" />
            <h1 className="text-xl font-semibold">Completing sign-in</h1>
            <p className="mt-2 text-sm text-muted-foreground">
              Verifying your identity securely…
            </p>
          </>
        )}
      </div>
    </main>
  );
}

export default function OIDCCallbackPage() {
  return (
    <Suspense
      fallback={
        <main className="flex min-h-screen items-center justify-center">
          <Loader2 className="h-8 w-8 animate-spin text-primary" />
        </main>
      }
    >
      <OIDCCallback />
    </Suspense>
  );
}
