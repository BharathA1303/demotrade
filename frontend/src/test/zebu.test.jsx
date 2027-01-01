import { StrictMode } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import api from "../services/api";
import { useAuthStore } from "../stores/useAuthStore";
import { useBrokerStore } from "../stores/useBrokerStore";
import { zebuView } from "../components/broker/zebu";
import BrokerSelectPage from "../pages/BrokerSelectPage";
import BrokersPage from "../pages/BrokersPage";
import BrokerCallbackPage from "../pages/BrokerCallbackPage";
import ZebuReturnPage from "../pages/ZebuReturnPage";

const MYNT = "https://go.mynt.in/OAuthlogin/authorize/oauth?client_id=TEST&state=s";
const initial = useBrokerStore.getState();
const assign = vi.fn();

const server = (zebu = {}, others = {}) => {
  const brokers = {
    zebu: { connected: false, available: true, state: "disconnected", ...zebu },
    aliceblue: { connected: false, ...others.aliceblue },
    zerodha: { connected: false },
  };
  return { any_connected: Object.values(brokers).some((b) => b.connected), brokers, server_ip: null };
};
const connected = (extra = {}) => ({
  connected: true, state: "connected", feed: "live", broker_user_id: "•••••001", ...extra,
});
const refused = (code, detail, status = 409) => Object.assign(new Error("x"), { response: { status, data: { code, detail } } });

/** GET answers by address. */
function serve(routes) {
  api.get.mockImplementation(async (url) => {
    if (!(url in routes)) throw new Error(`unexpected GET ${url}`);
    return { data: routes[url] };
  });
}

function open(path) {
  return render(
    <StrictMode>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/select-broker" element={<BrokerSelectPage />} />
          <Route path="/brokers" element={<BrokersPage />} />
          <Route path="/broker/callback" element={<BrokerCallbackPage />} />
          <Route path="/broker/zebu/return" element={<ZebuReturnPage />} />
          <Route path="/dashboard" element={<p>dashboard</p>} />
        </Routes>
      </MemoryRouter>
    </StrictMode>,
  );
}

beforeEach(() => {
  vi.useRealTimers();
  api.get.mockReset(); api.post.mockReset(); api.delete.mockReset(); assign.mockReset();
  useBrokerStore.setState(initial, true);
  useAuthStore.setState({ user: { id: "u1" }, initializing: false });
  vi.stubGlobal("location", { ...window.location, assign, search: "", origin: "https://papertrade.test" });
});

describe("starting from the first-run page", () => {
  it("goes straight to MYNT, once, with no form and no credential lookup", async () => {
    serve({ "/broker/all-status": server(), "/broker/zebu/connect": { redirect_url: MYNT } });
    open("/select-broker");
    fireEvent.click(screen.getByRole("radio", { name: /Zebull/ }));
    expect(screen.getByText(/You’ll sign in on MYNT\. PaperTrade uses your connection for live prices\. Trades stay simulated\./)).toBeTruthy();
    const go = screen.getByRole("button", { name: "Continue with Zebu" });
    fireEvent.click(go);
    fireEvent.click(go);
    await waitFor(() => expect(assign).toHaveBeenCalledWith(MYNT));
    expect(screen.getByRole("button", { name: "Opening MYNT…" }).disabled).toBe(true);
    const calls = api.get.mock.calls.filter(([u]) => u !== "/broker/all-status");
    expect(calls).toEqual([["/broker/zebu/connect", { params: { return_to: "onboarding" } }]]);
    expect(api.post).not.toHaveBeenCalled();
    expect(document.querySelector("input")).toBeNull();
  });

  it("works again when the browser's Back button restores the page", async () => {
    serve({ "/broker/all-status": server(), "/broker/zebu/connect": { redirect_url: MYNT } });
    open("/select-broker");
    fireEvent.click(screen.getByRole("radio", { name: /Zebull/ }));
    fireEvent.click(screen.getByRole("button", { name: "Continue with Zebu" }));
    await screen.findByRole("button", { name: "Opening MYNT…" });
    act(() => { window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true })); });
    expect(screen.getByRole("button", { name: "Continue with Zebu" }).disabled).toBe(false);
  });

  it("switches Zebu off when the server says so", async () => {
    serve({ "/broker/all-status": server({ available: false, state: "unavailable" }) });
    open("/select-broker");
    fireEvent.click(screen.getByRole("radio", { name: /Zebull/ }));
    const go = await screen.findByRole("button", { name: "Zebu is not available" });
    expect(go.disabled).toBe(true);
  });

  it("lets someone from the old login reconnect or delete the old details", async () => {
    serve({ "/broker/all-status": server({ state: "reconnect_required", reason: "upgrade", legacy_data: true }) });
    api.delete.mockResolvedValue({ data: {} });
    open("/select-broker");
    fireEvent.click(screen.getByRole("radio", { name: /Zebull/ }));
    await screen.findByText(/no longer needs your password/);
    fireEvent.click(screen.getByRole("button", { name: /Delete my old Zebu details/ }));
    await waitFor(() => expect(api.delete).toHaveBeenCalledWith("/broker/zebu/credentials"));
  });

  it("still asks Alice Blue users for their keys", async () => {
    serve({ "/broker/all-status": server(), "/broker/aliceblue/credentials": { configured: false } });
    open("/select-broker");
    fireEvent.click(screen.getByRole("radio", { name: /Alice Blue/ }));
    fireEvent.click(screen.getByRole("button", { name: /Continue with Alice Blue/ }));
    await screen.findByText("Add Broker Account");
    for (const [label, value] of [[/Paste AliceBlue App Key/, "K"], [/Paste apiSecret/, "S"], [/AB1234/, "AB1"]]) {
      fireEvent.change(screen.getByPlaceholderText(label), { target: { value } });
    }
    api.post.mockResolvedValueOnce({ data: {} }).mockResolvedValueOnce({ data: { success: true } });
    fireEvent.click(screen.getByRole("button", { name: /Add Broker/ }));
    await waitFor(() => expect(api.post.mock.calls.map(([u]) => u)).toEqual([
      "/broker/aliceblue/credentials", "/broker/aliceblue/refresh",
    ]));
    expect(api.post.mock.calls[0][1]).toMatchObject({ api_key: "K", api_secret: "S", client_id: "AB1" });
  });
});

describe("the Brokers page", () => {
  it("starts from there and keeps the current broker until Zebu has worked", async () => {
    serve({
      "/broker/all-status": server({}, { aliceblue: { connected: true, broker_user_id: "AB1" } }),
      "/broker/zebu/connect": { redirect_url: MYNT },
    });
    open("/brokers");
    await screen.findByText("Client ID: AB1");
    fireEvent.click(screen.getByRole("button", { name: "Continue with Zebu" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith(MYNT));
    expect(api.get).toHaveBeenCalledWith("/broker/zebu/connect", { params: { return_to: "brokers" } });
    expect(api.delete).not.toHaveBeenCalled();
  });

  it("shows the masked account, reconnects and disconnects", async () => {
    serve({ "/broker/all-status": server(connected()), "/broker/zebu/connect": { redirect_url: MYNT } });
    vi.stubGlobal("confirm", () => true);
    api.delete.mockRejectedValueOnce(refused(null, "down", 500)).mockResolvedValueOnce({ data: {} });
    open("/brokers");
    await screen.findByText("Account •••••001");
    expect(screen.getByText("Live prices are on. Trades stay simulated.")).toBeTruthy();
    expect(screen.queryByText(/expir/i)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(api.delete).toHaveBeenCalledTimes(1));
    expect(screen.getByText("Account •••••001")).toBeTruthy(); // a failed disconnect is not shown as done
    await waitFor(() => expect(screen.getByRole("button", { name: "Disconnect" }).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    await screen.findByText(/No broker connected yet/);
  });

  it("offers a retry while Zebu is down", async () => {
    serve({ "/broker/all-status": server(connected({ state: "temporarily_unavailable", feed: "unavailable" })) });
    api.post.mockRejectedValue(refused("temporarily_unavailable", "Zebu is not responding.", 503));
    open("/brokers");
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/broker/zebu/refresh"));
    expect(screen.getByText(/You are still signed in/)).toBeTruthy();
  });
});

describe("coming back from MYNT", () => {
  it.each([["onboarding", "dashboard"], ["brokers", "Account •••••001"]])(
    "completes once and returns to where it started: %s", async (from, landed) => {
      serve({ "/broker/all-status": server(connected()) });
      api.post.mockResolvedValue({ data: { result: "connected", status: { available: true, ...connected() } } });
      open(`/broker/zebu/return?result=continue&from=${from}`);
      await screen.findByText("Zebu is connected");
      expect(api.post.mock.calls).toEqual([["/broker/zebu/complete", { confirm_account: false }]]);
      await screen.findByText(landed, {}, { timeout: 3000 });
    },
  );

  it("waits for the PaperTrade session before finishing", async () => {
    useAuthStore.setState({ user: null, initializing: true });
    serve({ "/broker/all-status": server(connected()) });
    api.post.mockResolvedValue({ data: { result: "connected", status: { available: true, ...connected() } } });
    open("/broker/zebu/return?result=continue&from=brokers");
    expect(screen.getByText("Completing sign-in")).toBeTruthy();
    expect(api.post).not.toHaveBeenCalled();
    act(() => useAuthStore.setState({ user: { id: "u1" }, initializing: false }));
    await screen.findByText("Zebu is connected");
  });

  it("never says connected because of the address alone", async () => {
    api.post.mockRejectedValue(refused("expired", "This sign-in has expired. Please start again."));
    open("/broker/zebu/return?result=continue&from=onboarding");
    await screen.findByText("This sign-in has expired. Please start again.");
    expect(screen.queryByText("Zebu is connected")).toBeNull();
    expect(localStorage.getItem("alphasync_onboarded")).toBeNull();
  });

  it.each([
    ["cancelled", "Sign-in cancelled"], ["expired", "That sign-in has expired"],
    ["invalid", "We couldn’t match that sign-in"], ["failed", "Zebu sign-in didn’t finish"],
    ["connected", "Zebu sign-in didn’t finish"],
  ])("explains %s without calling the server", async (result, title) => {
    open(`/broker/zebu/return?result=${result}&from=https://evil.test`);
    expect(screen.getByText(title)).toBeTruthy();
    expect(api.post).not.toHaveBeenCalled();
  });

  it("separates being signed in from live prices", async () => {
    const status = { available: true, ...connected({ feed: "unavailable" }) };
    serve({ "/broker/all-status": server(status) });
    api.post.mockResolvedValue({ data: { result: "connected", status } });
    open("/broker/zebu/return?result=continue&from=onboarding");
    await screen.findByText(/live prices are not coming through/);
    fireEvent.click(screen.getByRole("button", { name: /Continue/ }));
    await screen.findByText("dashboard");
  });

  it("asks before changing to another Zebu account", async () => {
    serve({ "/broker/all-status": server(connected()) });
    api.post.mockResolvedValueOnce({ data: { result: "confirm_account", current_account: "•001", new_account: "•002" } });
    open("/broker/zebu/return?result=continue&from=brokers");
    await screen.findByText("Use a different Zebu account?");
    api.post.mockResolvedValueOnce({ data: { result: "connected", status: { available: true, ...connected() } } });
    fireEvent.click(screen.getByRole("button", { name: "Use •002" }));
    await screen.findByText("Zebu is connected");
    expect(api.post.mock.calls.at(-1)).toEqual(["/broker/zebu/complete", { confirm_account: true }]);
  });

  it("asks whose account it is the first time", async () => {
    serve({ "/broker/all-status": server() });
    api.post.mockResolvedValueOnce({ data: { result: "confirm_account", current_account: null, new_account: "•001" } });
    open("/broker/zebu/return?result=continue&from=onboarding");
    await screen.findByText("Is this your Zebu account?");
    expect(screen.getByText("You signed in on MYNT as •001.")).toBeTruthy();
    expect(localStorage.getItem("alphasync_onboarded")).toBeNull();
    api.post.mockResolvedValueOnce({ data: { result: "connected", status: { available: true, ...connected() } } });
    fireEvent.click(screen.getByRole("button", { name: "Yes, connect it" }));
    await screen.findByText("Zebu is connected");
    expect(api.post.mock.calls.at(-1)).toEqual(["/broker/zebu/complete", { confirm_account: true }]);
  });

  it("links nothing when the account is not theirs", async () => {
    serve({ "/broker/all-status": server() });
    api.post.mockResolvedValueOnce({ data: { result: "confirm_account", current_account: null, new_account: "•009" } });
    open("/broker/zebu/return?result=continue&from=brokers");
    api.post.mockResolvedValueOnce({ data: {} });
    fireEvent.click(await screen.findByRole("button", { name: "No, that isn’t mine" }));
    await screen.findByText(/No broker connected yet/);
    expect(api.post.mock.calls.at(-1)).toEqual(["/broker/zebu/cancel"]);
  });

  it("can keep the old account", async () => {
    serve({ "/broker/all-status": server(connected()) });
    api.post.mockResolvedValueOnce({ data: { result: "confirm_account", current_account: "•001", new_account: "•002" } });
    open("/broker/zebu/return?result=continue&from=brokers");
    api.post.mockResolvedValueOnce({ data: {} });
    fireEvent.click(await screen.findByRole("button", { name: "Keep •001" }));
    await screen.findByText("Account •••••001");
    expect(api.post.mock.calls.at(-1)).toEqual(["/broker/zebu/cancel"]);
  });

  it("waits for another tab that is finishing the same sign-in", async () => {
    serve({ "/broker/all-status": server(connected()) });
    api.post.mockRejectedValueOnce(refused("in_progress", "…"))
      .mockResolvedValueOnce({ data: { result: "connected", status: { available: true, ...connected() } } });
    open("/broker/zebu/return?result=continue&from=brokers");
    await screen.findByText("Zebu is connected", {}, { timeout: 4000 });
    expect(api.post).toHaveBeenCalledTimes(2);
  });
});

describe("the old callback page", () => {
  it("accepts no Zebu codes or tokens", async () => {
    window.location.search = "?broker=zebu&code=abc&susertoken=t";
    open("/broker/callback?broker=zebu&code=abc&susertoken=t");
    await screen.findByText("Connection failed");
    expect(api.post).not.toHaveBeenCalled();
  });

  it("still finishes Alice Blue", async () => {
    window.location.search = "?broker=aliceblue?authCode=c&userId=AB1";
    api.post.mockResolvedValue({ data: { success: true, broker_user_id: "AB1" } });
    open("/broker/callback?broker=aliceblue?authCode=c&userId=AB1");
    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/broker/aliceblue/callback", {
      auth_code: "c", state: "", broker_user_id: "AB1",
    }));
  });
});

it("has words for every state", () => {
  const seen = [
    { available: false }, { available: true, state: "disconnected" },
    { available: true, state: "reconnect_required" }, { available: true, state: "temporarily_unavailable" },
    ...["live", "connecting", "unavailable", "not_enabled"].map((feed) => ({ available: true, state: "connected", feed })),
  ].map((s) => zebuView(s).detail);
  expect(new Set(seen).size).toBe(seen.length);
});
