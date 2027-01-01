// BrokerSelectPage.jsx — first-run step: choose a broker and connect it for live prices
import { useState, useEffect, useLayoutEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { gsap } from "gsap";
import toast from "react-hot-toast";
import { ArrowRight, Check, Loader2, LogOut, ShieldCheck } from "lucide-react";
import { useBrokerStore } from "../stores/useBrokerStore";
import { useAuthStore } from "../stores/useAuthStore";
import usePageMeta from "../hooks/usePageMeta";
import { BROKERS } from "../components/broker/brokerMeta";
import AddBrokerAccountModal from "../components/broker/AddBrokerAccountModal";
import BrokerLogo from "../components/broker/BrokerLogo";
import PlugScene from "../components/broker/PlugScene";
import { ZEBU_INTRO, useZebuSignIn, zebuView } from "../components/broker/zebu";
import { PaperWaves } from "../components/auth/LoginScenery";
import "../styles/login.css";
import "../styles/broker-select.css";

const READY = BROKERS.filter((b) => b.active);
const SOON = BROKERS.filter((b) => !b.active);

/** Broker tiles that behave as one radio group: Tab enters it, arrow keys move the choice. */
function BrokerTiles({ selected, onSelect }) {
  const onKeyDown = (e) => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const tiles = [...e.currentTarget.querySelectorAll("[role=radio]")];
    const next = (tiles.indexOf(document.activeElement) + step + tiles.length) % tiles.length;
    tiles[next].focus();
    onSelect(READY[next].id);
  };
  return (
    <div className="bs-tiles" role="radiogroup" aria-label="Choose your broker" onKeyDown={onKeyDown}>
      {READY.map((broker, i) => (
        <div key={broker.id} className="bs-rise">
          <button type="button" role="radio" className="bs-tile"
                  aria-checked={selected === broker.id}
                  tabIndex={selected ? (selected === broker.id ? 0 : -1) : i === 0 ? 0 : -1}
                  onClick={() => onSelect(broker.id)}>
            <BrokerLogo broker={broker} size="lg" />
            <span className="bs-tile-name">{broker.name}</span>
            <span className="bs-tick"><Check size={15} strokeWidth={4} /></span>
          </button>
        </div>
      ))}
    </div>
  );
}

export default function BrokerSelectPage() {
  usePageMeta("Connect your broker");
  const navigate = useNavigate();
  const shellRef = useRef(null);
  const logout = useAuthStore((s) => s.logout);
  const [selectedBroker, setSelectedBroker] = useState(null);
  const [addBrokerModal, setAddBrokerModal] = useState(null);
  const [isTransitioning, setIsTransitioning] = useState(false);
  const [credentialsConfigured, setCredentialsConfigured] = useState(false);
  const brokerLoading = useBrokerStore((s) => s.loading);
  const fetchCredentialsStatus = useBrokerStore((s) => s.fetchCredentialsStatus);
  const fetchStatus = useBrokerStore((s) => s.fetchStatus);
  const refreshSession = useBrokerStore((s) => s.refreshSession);
  const storeOAuthContext = useBrokerStore((s) => s.storeOAuthContext);
  const clearCredentials = useBrokerStore((s) => s.clearCredentials);
  const zebu = useBrokerStore((s) => s.brokers.zebu);
  const deleteOldZebuData = useBrokerStore((s) => s.deleteOldZebuData);
  const zebuSignIn = useZebuSignIn("onboarding");

  useEffect(() => {
    (async () => {
      const connected = await fetchStatus();
      if (connected) {
        localStorage.setItem("alphasync_onboarded", "1");
        navigate("/dashboard", { replace: true });
      }
    })();
  }, [fetchStatus, navigate]);

  useEffect(() => {
    if (!selectedBroker) {
      setCredentialsConfigured(false);
      return;
    }
    const brokerDef = BROKERS.find((b) => b.id === selectedBroker);
    if (!brokerDef?.active || !brokerDef.requiresCredentials) {
      setCredentialsConfigured(false);
      return;
    }
    (async () => {
      const status = await fetchCredentialsStatus(brokerDef.broker);
      setCredentialsConfigured(Boolean(status?.configured));
    })();
  }, [selectedBroker, fetchCredentialsStatus]);

  const openCredentialsModal = (brokerDef) => {
    setAddBrokerModal({
      broker: brokerDef.broker,
      brokerName: brokerDef.name,
      color: brokerDef.color,
      logoText: brokerDef.logoText,
    });
  };

  const quickConnect = async (brokerDef) => {
    try {
      const result = await refreshSession(brokerDef.broker);
      if (result.reauth_required && result.redirect_url) {
        storeOAuthContext(brokerDef.broker, result.state);
        window.location.href = result.redirect_url;
        return;
      }
      handleConnected();
    } catch (err) {
      toast.error(err.message || "Failed to connect broker");
    }
  };

  const handleSignOut = async () => {
    await logout();
    navigate("/login", { replace: true });
  };

  const handleContinue = async () => {
    if (!selectedBroker) return;
    const brokerDef = BROKERS.find((b) => b.id === selectedBroker);
    if (!brokerDef || !brokerDef.active) return;
    if (brokerDef.broker === "zebu") {
      await zebuSignIn.start();
      return;
    }

    if (brokerDef.requiresCredentials) {
      const status = await fetchCredentialsStatus(brokerDef.broker);
      setCredentialsConfigured(Boolean(status?.configured));
      if (!status?.configured) {
        openCredentialsModal(brokerDef);
        return;
      }
    }
    await quickConnect(brokerDef);
  };

  const handleClearCredentials = async () => {
    const brokerDef = BROKERS.find((b) => b.id === selectedBroker);
    if (!brokerDef?.broker) return;
    if (!window.confirm(`Clear saved credentials for ${brokerDef.name}? Your PaperTrade account and trading data will not be affected.`)) {
      return;
    }
    try {
      await clearCredentials(brokerDef.broker);
      setCredentialsConfigured(false);
      toast.success(`Saved credentials for ${brokerDef.name} cleared. Enter fresh credentials to connect.`);
      openCredentialsModal(brokerDef);
    } catch (err) {
      toast.error(err.message || "Failed to clear credentials");
    }
  };

  const handleDeleteOldZebu = async () => {
    try {
      await deleteOldZebuData();
      toast.success("Your old Zebu login details are deleted.");
    } catch (err) {
      toast.error(err.message);
    }
  };

  const handleConnected = () => {
    setAddBrokerModal(null);
    localStorage.setItem("alphasync_onboarded", "1");
    setIsTransitioning(true);
    setTimeout(() => navigate("/dashboard"), 400);
  };

  useLayoutEffect(() => {
    if (!window.matchMedia("(prefers-reduced-motion: no-preference)").matches) return undefined;
    const ctx = gsap.context(() => {
      gsap.from(".bs-line > span", { yPercent: 115, duration: 0.8, ease: "power4.out", stagger: 0.09 });
      gsap.from(".bs-rise", { y: 26, autoAlpha: 0, duration: 0.6, ease: "power3.out", stagger: 0.07, delay: 0.25, clearProps: "all" });
    }, shellRef.current);
    return () => ctx.revert();
  }, []);

  const chosen = READY.find((b) => b.id === selectedBroker) || null;
  const isZebu = chosen?.broker === "zebu";
  const busy = brokerLoading || zebuSignIn.redirecting;
  const zebuOff = isZebu && !zebu.available;
  // A plain "disconnected" needs no words here, a lapsed or switched-off connection does.
  const zebuMessage = isZebu && zebu.state !== "disconnected" ? zebuView(zebu).detail : ZEBU_INTRO;

  return (
    <div ref={shellRef} className={`bs-shell${isTransitioning ? " is-leaving" : ""}`}>
      <PaperWaves />

      <header className="bs-top">
        <img src="/papertrade-logo.webp" alt="PaperTrade" width="250" height="58" />
        <button type="button" className="bs-signout" onClick={handleSignOut}>
          <LogOut size={17} /> Sign out
        </button>
      </header>

      <div className="bs-stage">
        <div className="bs-copy">
          <h1>
            <span className="bs-line"><span>Plug in</span></span>{" "}
            <span className="bs-line"><span>your broker.</span></span>
          </h1>
          <p className="bs-rise">
            Get live NSE and BSE prices from your own broker account. Every trade you place here stays practice.
          </p>
        </div>

        <PlugScene broker={chosen} busy={busy || isTransitioning} />

        <div className="bs-pick">
          <BrokerTiles selected={selectedBroker} onSelect={setSelectedBroker} />

          <div className="bs-soon bs-rise">
            <b>Coming soon</b>
            <ul>{SOON.map((b) => <li key={b.id}>{b.name}</li>)}</ul>
          </div>

          <div className="bs-rise">
            <button type="button" className="bs-go" onClick={handleContinue}
                    disabled={!chosen || busy || zebuOff} aria-busy={busy}>
              {busy ? (
                <><Loader2 size={20} className="bs-spin" /> {zebuSignIn.redirecting ? "Opening MYNT…" : "Connecting…"}</>
              ) : zebuOff ? (
                "Zebu is not available"
              ) : chosen ? (
                <>Continue with {isZebu ? "Zebu" : chosen.name} <ArrowRight size={20} strokeWidth={2.6} /></>
              ) : (
                "Select a broker to continue"
              )}
            </button>
          </div>

          <div className="bs-note bs-rise">
            {isZebu ? (
              <>
                <span role="status"><ShieldCheck size={17} /> {zebuMessage}</span>
                {zebu.legacyData && (
                  <button type="button" className="bs-clear" onClick={handleDeleteOldZebu}>Delete my old Zebu details</button>
                )}
              </>
            ) : credentialsConfigured && chosen?.broker ? (
              <>
                <span><ShieldCheck size={17} /> Keys saved, encrypted</span>
                <button type="button" onClick={() => openCredentialsModal(chosen)}
                        aria-label={`Update saved ${chosen.name} credentials`}>Update</button>
                <button type="button" className="bs-clear" onClick={handleClearCredentials}
                        aria-label="Clear saved credentials and start fresh">Start fresh</button>
              </>
            ) : (
              <span><ShieldCheck size={17} /> Credentials encrypted, never in plain text</span>
            )}
          </div>
        </div>
      </div>

      {addBrokerModal && (
        <div className="bs-modal">
          <AddBrokerAccountModal
            open={true}
            onClose={() => setAddBrokerModal(null)}
            broker={addBrokerModal.broker}
            brokerName={addBrokerModal.brokerName}
            color={addBrokerModal.color}
            logoText={addBrokerModal.logoText}
            onConnected={handleConnected}
          />
        </div>
      )}
    </div>
  );
}
