import { useEffect } from "react";
import toast from "react-hot-toast";
import { useBrokerStore } from "../../stores/useBrokerStore";

export const ZEBU_INTRO =
  "You’ll sign in on MYNT. PaperTrade uses your connection for live prices. Trades stay simulated.";

/** Words for a Zebu connection. Being signed in and having live prices are separate things. */
export function zebuView({ available, state, reason, feed }) {
  if (!available) {
    return { tone: "warn", label: "Not available", detail: "Zebu is not available right now." };
  }
  if (state === "reconnect_required") {
    return {
      tone: "warn",
      label: "Reconnect needed",
      detail: reason === "upgrade"
        ? "Zebu sign-in has changed. Please sign in once on MYNT. PaperTrade no longer needs your password."
        : "Your Zebu sign-in has ended. Please sign in again on MYNT.",
    };
  }
  if (state === "temporarily_unavailable") {
    return { tone: "warn", label: "Zebu not responding", detail: "You are still signed in. We will keep trying to reach Zebu." };
  }
  if (state !== "connected") {
    return { tone: "warn", label: "Not connected", detail: ZEBU_INTRO };
  }
  if (feed === "live") {
    return { tone: "good", label: "Connected", detail: "Live prices are on. Trades stay simulated." };
  }
  if (feed === "connecting") {
    return { tone: "wait", label: "Connected", detail: "You are signed in. Live prices are starting." };
  }
  if (feed === "not_enabled") {
    return { tone: "wait", label: "Connected", detail: "You are signed in. Prices load on request, live updates are not switched on yet." };
  }
  return { tone: "warn", label: "Live prices off", detail: "You are signed in, but live prices are not coming through. We will keep trying." };
}

/** Starts the MYNT sign-in from a page. `returnTo` is "onboarding" or "brokers". */
export function useZebuSignIn(returnTo) {
  const redirecting = useBrokerStore((s) => s.zebuRedirecting);
  const startZebu = useBrokerStore((s) => s.startZebu);
  const reset = useBrokerStore((s) => s.resetZebuRedirect);

  useEffect(() => {
    const onShow = (e) => { if (e.persisted) reset(); };
    window.addEventListener("pageshow", onShow);
    return () => window.removeEventListener("pageshow", onShow);
  }, [reset]);

  const start = async () => {
    try {
      await startZebu(returnTo);
    } catch (err) {
      toast.error(err.message);
    }
  };
  return { start, redirecting };
}
