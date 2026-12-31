// LoginPage.jsx — combined log in + create account, served on /, /login and /register
import { useState, useEffect, useLayoutEffect, useRef } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { gsap } from "gsap";
import { Eye, EyeOff, Loader2, Send } from "lucide-react";
import { useAuthStore } from "../stores/useAuthStore";
import toast from "react-hot-toast";
import usePageMeta from "../hooks/usePageMeta";
import { hasUserSessionCookie } from "../utils/authSessionCookie";
import PaperScene from "../components/auth/PaperScene";
import "../styles/login.css";

const MOTION_OK = "(prefers-reduced-motion: no-preference)";
const canAnimate = () => window.matchMedia(MOTION_OK).matches;

function PwdStrength({ password }) {
  const score = [
    password.length >= 8,
    /[A-Z]/.test(password),
    /[0-9]/.test(password),
    /[^A-Za-z0-9]/.test(password),
  ].filter(Boolean).length;
  const label = !password ? "" : score <= 1 ? "Weak" : score <= 2 ? "Okay" : "Strong";
  return (
    <div className="pt-strength" data-level={label.toLowerCase()}>
      {[1, 2, 3, 4].map((i) => <span key={i} className={password && i <= score ? "on" : ""} />)}
      <em aria-live="polite">{label}</em>
    </div>
  );
}

function Field({ id, label, action, children, ...input }) {
  return (
    <div className="pt-field">
      <div className="pt-field-head">
        <label htmlFor={id}>{label}</label>
        {action}
      </div>
      <div className="pt-input">
        <input id={id} required {...input} />
        {children}
      </div>
    </div>
  );
}

function PasswordField(props) {
  const [shown, setShown] = useState(false);
  return (
    <Field {...props} type={shown ? "text" : "password"}>
      <button type="button" className="pt-eye" onClick={() => setShown(!shown)}
              aria-label={shown ? "Hide password" : "Show password"}>
        {shown ? <EyeOff size={20} /> : <Eye size={20} />}
      </button>
    </Field>
  );
}

function SubmitButton({ loading, loadingText, children }) {
  return (
    <button type="submit" className="pt-submit" disabled={loading}>
      <span>{loading ? loadingText : children}</span>
      {loading ? <Loader2 size={20} className="pt-spin" /> : <Send size={20} className="pt-send" />}
    </button>
  );
}

function GoogleButton({ loading, onClick, children }) {
  return (
    <>
      <div className="pt-or"><span>or</span></div>
      <button type="button" className="pt-google" onClick={onClick} disabled={loading}>
        <svg width="20" height="20" viewBox="0 0 48 48" aria-hidden="true">
          <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
          <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
          <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
          <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
        </svg>
        {children}
      </button>
    </>
  );
}

export default function LoginPage() {
  const { pathname } = useLocation();
  const [tab, setTab] = useState(pathname === "/register" ? "register" : "login");
  usePageMeta(
    tab === "login" ? "Log in" : "Create your account",
    "Start paper trading for free. ₹10L virtual capital, live NSE/BSE data, zero risk."
  );
  const [loginEmail, setLoginEmail]     = useState("");
  const [loginPass, setLoginPass]       = useState("");
  const [loginLoading, setLoginLoading] = useState(false);
  const [regFname, setRegFname]         = useState("");
  const [regLname, setRegLname]         = useState("");
  const [regEmail, setRegEmail]         = useState("");
  const [regPass, setRegPass]           = useState("");
  const [regAgree, setRegAgree]         = useState(false);
  const [regLoading, setRegLoading]     = useState(false);
  const [googleLoading, setGoogleLoading] = useState(false);

  const shellRef   = useRef(null);
  const sheetRef   = useRef(null);
  const bodyRef    = useRef(null);
  const prevHeight = useRef(null);

  // Entrance: the sheet feeds in like printer paper, the headline rises, the stamp lands.
  useLayoutEffect(() => {
    if (!canAnimate()) return undefined;
    let cancelled = false;
    const ctx = gsap.context(() => {
      gsap.timeline()
        .set(sheetRef.current, { yPercent: -101 })
        .to(sheetRef.current, { yPercent: -58, duration: 0.38, ease: "power2.inOut" })
        .to(sheetRef.current, { yPercent: -24, duration: 0.34, ease: "power2.inOut" })
        .to(sheetRef.current, { yPercent: 0, duration: 0.55, ease: "power3.out", clearProps: "transform" });
      gsap.set(".pt-line > span", { yPercent: 115 });
      gsap.set(".pt-stamp", { autoAlpha: 0 });
      gsap.from(".pt-sub", { autoAlpha: 0, y: 18, duration: 0.7, ease: "power3.out", delay: 0.6 });
    }, shellRef);

    // Wait briefly for the display font so the headline doesn't swap mid-animation.
    Promise.race([
      document.fonts?.load('1em "Rozha One"').catch(() => {}),
      new Promise((resolve) => { setTimeout(resolve, 700); }),
    ]).then(() => {
      if (cancelled) return;
      ctx.add(() => {
        gsap.timeline()
          .to(".pt-line > span", { yPercent: 0, duration: 0.95, ease: "expo.out", stagger: 0.12 })
          .fromTo(".pt-stamp",
            { autoAlpha: 0, scale: 2.4, rotation: 6 },
            { autoAlpha: 1, scale: 1, rotation: -9, duration: 0.38, ease: "power4.in" }, "-=0.25")
          .fromTo(".pt-headline", { y: 0 }, { y: 5, duration: 0.07, yoyo: true, repeat: 1 });
      });
    });

    return () => { cancelled = true; ctx.revert(); };
  }, []);

  // Tab change: the paper grows or shrinks to fit the new form.
  const switchTab = (next) => {
    if (next === tab) return;
    prevHeight.current = bodyRef.current?.offsetHeight ?? null;
    setTab(next);
  };

  useLayoutEffect(() => {
    const body = bodyRef.current;
    const from = prevHeight.current;
    prevHeight.current = null;
    if (from == null || !canAnimate()) return undefined;
    const ctx = gsap.context(() => {
      gsap.fromTo(body, { height: from, overflow: "hidden" },
        { height: body.offsetHeight, duration: 0.5, ease: "power3.inOut", clearProps: "height,overflow" });
      gsap.from(".pt-reveal > *", { autoAlpha: 0, y: 14, duration: 0.4, ease: "power2.out", stagger: 0.04, delay: 0.12 });
    }, body);
    return () => ctx.revert();
  }, [tab]);

  const nudgeSheet = () => {
    if (!sheetRef.current || !canAnimate()) return;
    gsap.fromTo(sheetRef.current, { x: 0 },
      { keyframes: { x: [0, -9, 8, -5, 3, 0] }, duration: 0.45, ease: "power1.inOut", clearProps: "transform" });
  };

  const loginWithEmail     = useAuthStore((s) => s.loginWithEmail);
  const loginWithGoogle    = useAuthStore((s) => s.loginWithGoogle);
  const registerWithEmail  = useAuthStore((s) => s.registerWithEmail);
  const resendVerification = useAuthStore((s) => s.resendVerification);
  const existingUser       = useAuthStore((s) => s.user);
  const navigate           = useNavigate();
  const [searchParams]     = useSearchParams();
  const adminIntent        = (searchParams.get("intent") || "").toLowerCase() === "admin";

  const routeByAccountStatus = (profile) => {
    const status   = (profile?.account_status || "active").toLowerCase();
    const isActive = status === "active" && profile?.is_active !== false;
    if (isActive) {
      if (adminIntent) {
        if ((profile?.role || "").toLowerCase() === "admin") {
          navigate("/admin/panel");
        } else {
          toast.error(`Signed in as ${profile?.email || "this account"}, but it is not an admin account.`);
          navigate("/admin");
        }
        return;
      }
      localStorage.setItem("alphasync_trading_mode", "demo");
      localStorage.setItem("alphasync_onboarded", "1");
      navigate("/dashboard");
    } else {
      navigate("/account-status");
    }
  };

  const hasPhone = (profile) => {
    if ((profile?.role || "").toLowerCase() === "admin") return true;
    return Boolean(profile?.phone);
  };

  const handleAuthSuccess = (profile) => {
    if (!hasPhone(profile)) { navigate("/collect-phone"); return; }
    routeByAccountStatus(profile);
  };

  useEffect(() => {
    if (!existingUser || adminIntent) return;
    if (!hasUserSessionCookie()) return;
    handleAuthSuccess(existingUser);
  }, [existingUser, adminIntent]);

  const handleLogin = async (e) => {
    e.preventDefault();
    setLoginLoading(true);
    try {
      const result = await loginWithEmail(loginEmail, loginPass);
      if ((result?.user?.account_status || "active") !== "active") {
        toast("Login successful. Your account is pending review.");
      } else {
        toast.success("Welcome back!");
      }
      handleAuthSuccess(result?.user);
    } catch (err) {
      nudgeSheet();
      const code = err.code;
      if (code === "auth/email-not-verified") {
        try { await resendVerification(loginEmail, loginPass); toast.error("Email not verified. We sent a new verification link."); }
        catch  { toast.error("Email not verified. Check your inbox."); }
        navigate("/verify-email", { state: { email: loginEmail, password: loginPass } });
        return;
      } else if (code === "auth/user-not-found" || code === "auth/wrong-password" || code === "auth/invalid-credential") {
        toast.error("Invalid email or password");
      } else if (code === "auth/too-many-requests") {
        toast.error("Too many attempts. Try again later.");
      } else {
        toast.error(err.message || "Login failed");
      }
    } finally { setLoginLoading(false); }
  };

  const handleRegister = async (e) => {
    e.preventDefault();
    if (regPass.length < 6) return toast.error("Password must be at least 6 characters");
    setRegLoading(true);
    try {
      const fullName = (regFname + " " + regLname).trim();
      const result   = await registerWithEmail(regEmail, regPass, fullName, "");
      if (result.needsVerification) {
        navigate("/verify-email", { state: { email: regEmail, password: regPass } });
      } else {
        localStorage.setItem("alphasync_trading_mode", "demo");
        localStorage.setItem("alphasync_onboarded", "1");
        navigate("/dashboard");
      }
    } catch (err) {
      nudgeSheet();
      const code = err.code;
      if (code === "auth/email-already-in-use") toast.error("Email already registered. Try signing in.");
      else if (code === "auth/weak-password")   toast.error("Password is too weak.");
      else toast.error(err.message || "Registration failed");
    } finally { setRegLoading(false); }
  };

  const handleGoogleLogin = async () => {
    setGoogleLoading(true);
    try {
      const result = await loginWithGoogle("login");
      const email  = result?.user?.email || "selected Google account";
      if ((result?.user?.account_status || "active") !== "active") {
        toast(`Signed in as ${email}. Your account is under review.`);
      } else {
        toast.success(`Welcome back, ${email}!`);
      }
      handleAuthSuccess(result?.user);
    } catch (err) {
      if (err.response?.status === 404) { toast.error("Account not found. Please create an account first."); switchTab("register"); return; }
      if (err.code !== "auth/popup-closed-by-user") toast.error(err.message || "Google sign-in failed");
    } finally { setGoogleLoading(false); }
  };

  const handleGoogleRegister = async () => {
    setGoogleLoading(true);
    try {
      const result = await loginWithGoogle("register");
      const email  = result?.user?.email || "selected Google account";
      if ((result?.user?.account_status || "active") !== "active") {
        toast.success(`Registered as ${email}. Account pending approval.`);
      } else {
        toast.success(result.isNew ? `Welcome to PaperTrade, ${email}!` : `Welcome back, ${email}!`);
      }
      handleAuthSuccess(result?.user);
    } catch (err) {
      if (err.code !== "auth/popup-closed-by-user") toast.error(err.message || "Google sign-up failed");
    } finally { setGoogleLoading(false); }
  };

  const handleForgotPassword = async () => {
    if (!loginEmail) return toast.error("Enter your email first");
    try {
      const { resetPassword } = useAuthStore.getState();
      await resetPassword(loginEmail);
      toast.success("Password reset email sent!");
    } catch { toast.error("Could not send reset email."); }
  };

  const isLogin = tab === "login";

  return (
    <div className="pt-shell" ref={shellRef}>
      <section className="pt-hero">
        <header className="pt-top">
          <a href="/" className="pt-brand">
            <img src="/papertrade-logo-on-dark.webp" alt="PaperTrade" width="914" height="213" />
          </a>
          <a href="/admin" className="pt-admin">Admin panel</a>
        </header>

        <div className="pt-copy">
          <div className="pt-title">
            <h1 className="pt-headline">
              <span className="pt-line"><span>Big trades.</span></span>{" "}
              <span className="pt-line pt-accent"><span>Paper money.</span></span>
            </h1>
            <span className="pt-stamp" aria-hidden="true">Not legal tender</span>
          </div>
          <p className="pt-sub">
            Start with {"₹"}10,00,000 in virtual cash and trade live NSE and BSE prices.
            <span className="pt-sub-more"> Get one wrong and nothing real is lost.</span>
          </p>
        </div>

        <PaperScene />
      </section>

      <main className="pt-slot">
        <div className="pt-sheet" ref={sheetRef}>
          <div className="pt-sheet-head">
            <h2>{isLogin ? "Welcome back" : "Open your account"}</h2>
            <p>{isLogin ? "Log in to your paper trading account." : "It’s free, and there’s no real money involved."}</p>
          </div>

          <div className="pt-tabs" data-tab={tab}>
            <button type="button" aria-pressed={isLogin} onClick={() => switchTab("login")}>Log in</button>
            <button type="button" aria-pressed={!isLogin} onClick={() => switchTab("register")}>Create account</button>
          </div>

          <div ref={bodyRef}>
            {isLogin ? (
              <div key="login">
                <form className="pt-reveal" onSubmit={handleLogin}>
                  <Field id="login-email" label="Email" type="email" placeholder="you@email.com" autoComplete="email"
                         value={loginEmail} onChange={(e) => setLoginEmail(e.target.value)} />
                  <PasswordField id="login-pass" label="Password" placeholder="Your password" autoComplete="current-password"
                         value={loginPass} onChange={(e) => setLoginPass(e.target.value)}
                         action={<button type="button" className="pt-link" onClick={handleForgotPassword}>Forgot password?</button>} />
                  <SubmitButton loading={loginLoading} loadingText="Logging in">Log in</SubmitButton>
                </form>
                <GoogleButton loading={googleLoading} onClick={handleGoogleLogin}>
                  {googleLoading ? "Logging in with Google" : "Continue with Google"}
                </GoogleButton>
                <p className="pt-terms">
                  By logging in, you agree to our <a href="/terms">Terms &amp; Privacy Policy</a>
                </p>
              </div>
            ) : (
              <div key="register">
                <form className="pt-reveal" onSubmit={handleRegister}>
                  <div className="pt-pair">
                    <Field id="reg-first" label="First name" type="text" placeholder="First name" autoComplete="given-name"
                           value={regFname} onChange={(e) => setRegFname(e.target.value)} />
                    <Field id="reg-last" label="Last name" type="text" placeholder="Last name" autoComplete="family-name"
                           value={regLname} onChange={(e) => setRegLname(e.target.value)} />
                  </div>
                  <Field id="reg-email" label="Email" type="email" placeholder="you@email.com" autoComplete="email"
                         value={regEmail} onChange={(e) => setRegEmail(e.target.value)} />
                  <div>
                    <PasswordField id="reg-pass" label="Password" placeholder="At least 6 characters" autoComplete="new-password"
                           value={regPass} onChange={(e) => setRegPass(e.target.value)} />
                    <PwdStrength password={regPass} />
                  </div>
                  <label className="pt-agree">
                    <input type="checkbox" required checked={regAgree} onChange={(e) => setRegAgree(e.target.checked)} />
                    <span>I agree to the <a href="/terms">Terms of Service</a> and <a href="/privacy">Privacy Policy</a></span>
                  </label>
                  <SubmitButton loading={regLoading} loadingText="Creating account">Create account</SubmitButton>
                </form>
                <GoogleButton loading={googleLoading} onClick={handleGoogleRegister}>
                  {googleLoading ? "Signing up with Google" : "Sign up with Google"}
                </GoogleButton>
              </div>
            )}
          </div>
        </div>
      </main>
    </div>
  );
}
