// ZebuReturnPage.jsx — where the browser lands after MYNT. The server decides if it worked.
import { useCallback, useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { ArrowRight, Loader2 } from "lucide-react";
import { useAuthStore } from "../stores/useAuthStore";
import { useBrokerStore } from "../stores/useBrokerStore";
import usePageMeta from "../hooks/usePageMeta";
import { getBrokerMeta } from "../components/broker/brokerMeta";
import { useZebuSignIn, zebuView } from "../components/broker/zebu";
import PlugScene from "../components/broker/PlugScene";
import { PaperWaves } from "../components/auth/LoginScenery";
import "../styles/login.css";
import "../styles/broker-select.css";

// The address bar only ever picks one of these, it never supplies a destination.
const PLACES = {
  onboarding: { done: "/dashboard", back: "/select-broker" },
  brokers: { done: "/brokers", back: "/brokers" },
};

const NOT_FINISHED = {
  cancelled: ["Sign-in cancelled", "Nothing was changed. You can try again whenever you like."],
  expired: ["That sign-in has expired", "Please start again. It only takes a moment."],
  invalid: ["We couldn’t match that sign-in", "Please start again from this browser."],
  failed: ["Zebu sign-in didn’t finish", "Nothing was changed. Please try again."],
};

export default function ZebuReturnPage() {
  usePageMeta("Connecting Zebu");
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const result = params.get("result");
  const from = Object.hasOwn(PLACES, params.get("from") || "") ? params.get("from") : "brokers";
  const place = PLACES[from];

  // After a full page load the PaperTrade session takes a moment to come back.
  const signedIn = useAuthStore((s) => Boolean(s.user) && !s.initializing);
  const completeZebu = useBrokerStore((s) => s.completeZebu);
  const cancelZebu = useBrokerStore((s) => s.cancelZebu);
  const signIn = useZebuSignIn(from);

  const [view, setView] = useState(() => {
    if (result === "continue") return { step: "completing" };
    const [title, text] = NOT_FINISHED[result] || NOT_FINISHED.failed;
    return { step: "stopped", title, text };
  });

  const finish = useCallback(async (confirm) => {
    try {
      const data = await completeZebu(confirm);
      if (data.result === "confirm_account") {
        return { step: "confirm", current: data.current_account, next: data.new_account };
      }
      localStorage.setItem("alphasync_onboarded", "1");
      const feed = data.status?.feed;
      return { step: "connected", feed, detail: zebuView(data.status || {}).detail };
    } catch (err) {
      return { step: "stopped", title: "Zebu isn’t connected", text: err.message };
    }
  }, [completeZebu]);

  useEffect(() => {
    if (result !== "continue" || !signedIn) return undefined;
    let active = true;
    finish(false).then((next) => { if (active) setView(next); });
    return () => { active = false; };
  }, [result, signedIn, finish]);

  // With prices on their way there is nothing to read here, so move on by ourselves.
  const moveOn = view.step === "connected" && ["live", "connecting"].includes(view.feed);
  useEffect(() => {
    if (!moveOn) return undefined;
    const timer = setTimeout(() => navigate(place.done, { replace: true }), 1200);
    return () => clearTimeout(timer);
  }, [moveOn, navigate, place.done]);

  const useNewAccount = async () => {
    setView({ step: "completing" });
    setView(await finish(true));
  };
  const keepAccount = async () => {
    await cancelZebu();
    navigate(place.back, { replace: true });
  };

  const working = view.step === "completing";
  return (
    <div className="bs-shell">
      <PaperWaves />
      <main className="bs-return" aria-live="polite" aria-busy={working}>
        <PlugScene broker={view.step === "stopped" ? null : getBrokerMeta("zebu")} busy={working} />

        {working && (
          <>
            <h1>Completing sign-in</h1>
            <p><Loader2 size={18} className="bs-spin" style={{ display: "inline", verticalAlign: "-3px" }} /> Checking with Zebu…</p>
          </>
        )}

        {view.step === "confirm" && (
          <>
            <h1>{view.current ? "Use a different Zebu account?" : "Is this your Zebu account?"}</h1>
            <p>
              {view.current
                ? `You were connected with ${view.current}. You just signed in as ${view.next}.`
                : `You signed in on MYNT as ${view.next}.`}
            </p>
            <div className="bs-return-actions">
              <button type="button" className="bs-go" onClick={useNewAccount}>
                {view.current ? `Use ${view.next}` : "Yes, connect it"}
              </button>
              <button type="button" className="bs-plain" onClick={keepAccount}>
                {view.current ? `Keep ${view.current}` : "No, that isn’t mine"}
              </button>
            </div>
          </>
        )}

        {view.step === "connected" && (
          <>
            <h1>Zebu is connected</h1>
            <p>{view.detail}</p>
            <div className="bs-return-actions">
              <button type="button" className="bs-go" onClick={() => navigate(place.done, { replace: true })}>
                Continue <ArrowRight size={20} strokeWidth={2.6} />
              </button>
            </div>
          </>
        )}

        {view.step === "stopped" && (
          <>
            <h1>{view.title}</h1>
            <p>{view.text}</p>
            <div className="bs-return-actions">
              <button type="button" className="bs-go" onClick={signIn.start}
                      disabled={signIn.redirecting} aria-busy={signIn.redirecting}>
                {signIn.redirecting ? "Opening MYNT…" : "Try again"}
              </button>
              <button type="button" className="bs-plain" onClick={() => navigate(place.back, { replace: true })}>
                Go back
              </button>
            </div>
          </>
        )}
      </main>
    </div>
  );
}
