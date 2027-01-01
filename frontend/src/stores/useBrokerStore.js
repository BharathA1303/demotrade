import { create } from 'zustand';
import api from '../services/api';

const ZEBU_START = {
    status: 'disconnected', brokerUserId: null, tokenExpiry: null,
    available: true, state: 'disconnected', reason: null, feed: null, legacyData: false,
};

/** Zebu's server state. `status` is the shared summary, the rest is for Zebu's own screens. */
const readZebu = (s) => ({
    status: s.connected ? 'connected' : s.state === 'reconnect_required' ? 'expired' : 'disconnected',
    brokerUserId: s.broker_user_id || null,
    available: s.available,
    state: s.state,
    reason: s.reason || null,
    feed: s.feed || null,
    legacyData: Boolean(s.legacy_data),
});

const failure = (err, fallback) => {
    const error = new Error(err.response?.data?.detail || fallback);
    error.code = err.response?.data?.code || null;
    return error;
};

const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

// React may run an effect twice, and the sign-in code works once: share one request.
let zebuCompletion = null;

/**
 * Multi-broker connection store.
 *
 * Tracks connection state for Zebu, Alice Blue, and Zerodha.
 * Users must connect at least one broker to use demo trading.
 */
export const useBrokerStore = create((set, get) => ({
    // ─── Per-broker status ───────────────────────────────────────────
    brokers: {
        zebu: ZEBU_START,
        aliceblue: { status: 'disconnected', brokerUserId: null, tokenExpiry: null, credentialsConfigured: false, apiKeyPreview: null },
        zerodha: { status: 'disconnected', brokerUserId: null, tokenExpiry: null, credentialsConfigured: false, apiKeyPreview: null },
    },

    /** True once the server-confirmed broker status has been fetched at least once */
    statusLoaded: false,

    /** True if at least one broker is connected */
    anyConnected: false,

    /** True while an API call is in-flight */
    loading: false,

    /** Last error message */
    error: null,

    /** True from pressing "Continue with Zebu" until the browser leaves for MYNT */
    zebuRedirecting: false,

    /** The public IP of the backend server (used for IP whitelisting guidelines) */
    serverIp: null,

    // ─── Helpers ─────────────────────────────────────────────────────

    _setBroker: (broker, patch) =>
        set((s) => ({
            brokers: { ...s.brokers, [broker]: { ...s.brokers[broker], ...patch } },
        })),

    _refreshAnyConnected: () => {
        const { brokers } = get();
        const any = Object.values(brokers).some((b) => b.status === 'connected');
        set({ anyConnected: any });
    },

    // ─── OAuth flow: initiate connect (returns redirect URL) ─────────

    /**
     * Start broker OAuth — returns { redirect_url, state }.
     * Caller should do window.location.href = redirect_url.
     */
    connect: async (broker) => {
        set({ loading: true, error: null });
        try {
            const endpointMap = {
                aliceblue: '/broker/aliceblue/connect',
                zerodha: '/broker/zerodha/connect',
            };
            const endpoint = endpointMap[broker];
            if (!endpoint) throw new Error(`Unsupported broker: ${broker}`);
            const res = await api.get(endpoint);
            get()._setBroker(broker, { status: 'connecting' });
            set({ loading: false });
            return res.data; // { redirect_url, state }
        } catch (err) {
            const msg = err.response?.data?.detail || 'Failed to initiate connection';
            set({ loading: false, error: msg });
            throw new Error(msg);
        }
    },

    /**
     * Exchange OAuth callback params for a stored token.
     * Called from BrokerCallbackPage after the broker redirects back.
     */
    handleCallback: async (broker, params = {}) => {
        set({ loading: true, error: null });
        try {
            let res;
            if (broker === 'aliceblue') {
                res = await api.post('/broker/aliceblue/callback', {
                    auth_code: params.authCode || '',
                    state: params.state || '',
                    broker_user_id: params.brokerUserId || '',
                });
            } else if (broker === 'zerodha') {
                res = await api.post('/broker/zerodha/callback', {
                    request_token: params.requestToken || params.authCode || '',
                    state: params.state || '',
                });
            } else {
                throw new Error(`Unknown broker: ${broker}`);
            }
            get()._setBroker(broker, {
                status: 'connected',
                brokerUserId: res.data.broker_user_id,
            });
            set({ loading: false, anyConnected: true });
            get().clearOAuthContext();
            return res.data;
        } catch (err) {
            const msg = err.response?.data?.detail || 'Broker callback failed';
            get()._setBroker(broker, { status: 'disconnected' });
            set({ loading: false, error: msg });
            throw new Error(msg);
        }
    },

    /**
     * Disconnect a specific broker.
     */
    disconnect: async (broker) => {
        set({ loading: true, error: null });
        try {
            const endpointMap = {
                aliceblue: '/broker/aliceblue/disconnect',
                zerodha: '/broker/zerodha/disconnect',
            };
            await api.delete(endpointMap[broker] || `/broker/${broker}/disconnect`);
            get()._setBroker(broker, { status: 'disconnected', brokerUserId: null, tokenExpiry: null });
            if (broker === 'zebu') get()._setBroker(broker, { state: 'disconnected', reason: null, feed: null });
            set({ loading: false });
            get()._refreshAnyConnected();
            return true;
        } catch (err) {
            const msg = err.response?.data?.detail || 'Disconnect failed';
            set({ loading: false, error: msg });
            return false;
        }
    },

    // ─── Zebu: sign in on MYNT, nothing typed or stored here ─────────

    /** Leave for MYNT. `returnTo` is "onboarding" or "brokers". */
    startZebu: async (returnTo) => {
        if (get().zebuRedirecting) return;
        set({ zebuRedirecting: true, error: null });
        try {
            const res = await api.get('/broker/zebu/connect', { params: { return_to: returnTo } });
            window.location.assign(res.data.redirect_url);
        } catch (err) {
            set({ zebuRedirecting: false });
            throw failure(err, 'Could not reach Zebu. Please try again.');
        }
    },

    /** For when the browser's Back button restores this page from memory. */
    resetZebuRedirect: () => set({ zebuRedirecting: false }),

    /** Finish after MYNT sent the browser back. Only the server decides whether it worked. */
    completeZebu: (confirmAccountChange = false) => {
        zebuCompletion ??= (async () => {
            try {
                for (let attempt = 0; ; attempt += 1) {
                    try {
                        const res = await api.post('/broker/zebu/complete', {
                            confirm_account_change: confirmAccountChange,
                        });
                        if (res.data.status) {
                            get()._setBroker('zebu', readZebu(res.data.status));
                            await get().fetchStatus();
                        }
                        return res.data;
                    } catch (err) {
                        // Another tab is finishing the same sign-in, so wait for its result
                        if (err.response?.data?.code !== 'in_progress' || attempt >= 15) {
                            throw failure(err, 'Zebu could not be connected. Please try again.');
                        }
                        await wait(1500);
                    }
                }
            } finally {
                zebuCompletion = null;
            }
        })();
        return zebuCompletion;
    },

    /** Give up on the sign-in in progress. An existing connection stays. */
    cancelZebu: async () => {
        try {
            await api.post('/broker/zebu/cancel');
        } catch {
            // it expires by itself within minutes
        }
    },

    /** Delete the login details that the old password sign-in saved. */
    deleteOldZebuData: async () => {
        try {
            await api.delete('/broker/zebu/credentials');
        } catch (err) {
            throw failure(err, 'Your old details could not be deleted. Please try again.');
        }
        await get().fetchStatus();
    },

    /** Ask the server to renew the session now. */
    retryZebu: async () => {
        set({ loading: true, error: null });
        try {
            await api.post('/broker/zebu/refresh');
        } catch (err) {
            throw failure(err, 'Zebu is not responding. Please try again shortly.');
        } finally {
            set({ loading: false });
            await get().fetchStatus();
        }
    },

    /**
     * Refresh broker session — reuses stored token if valid, otherwise
     * returns OAuth redirect URL for re-authentication.
     */
    refreshSession: async (broker) => {
        set({ loading: true, error: null });
        try {
            const res = await api.post(`/broker/${broker}/refresh`);
            if (res.data.reauth_required) {
                set({ loading: false });
                return res.data; // { redirect_url, state, reauth_required: true }
            }
            get()._setBroker(broker, { status: 'connected' });
            set({ loading: false, anyConnected: true });
            return res.data;
        } catch (err) {
            const msg = err.response?.data?.detail || 'Session refresh failed';
            set({ loading: false, error: msg });
            throw new Error(msg);
        }
    },

    /**
     * Persist OAuth context before redirecting to a broker login page.
     */
    storeOAuthContext: (broker, state) => {
        try {
            localStorage.setItem('broker_oauth_broker', broker);
            if (state) localStorage.setItem('broker_oauth_state', state);
        } catch {
            // localStorage unavailable
        }
    },

    clearOAuthContext: () => {
        try {
            localStorage.removeItem('broker_oauth_broker');
            localStorage.removeItem('broker_oauth_state');
        } catch {
            // ignore
        }
    },

    /**
     * Fetch status for all brokers. Call on app mount / dashboard load.
     * This is the server-confirmed source of truth for the onboarding gate.
     */
    fetchStatus: async () => {
        try {
            const res = await api.get('/broker/all-status');
            const { brokers: statuses, any_connected } = res.data;
            const updated = { ...get().brokers };
            for (const [broker, s] of Object.entries(statuses)) {
                if (broker === 'zebu') {
                    updated.zebu = readZebu(s);
                } else if (updated[broker]) {
                    updated[broker] = {
                        ...updated[broker],
                        status: s.connected ? 'connected' : s.is_expired ? 'expired' : 'disconnected',
                        brokerUserId: s.broker_user_id || null,
                        tokenExpiry: s.token_expiry || null,
                    };
                }
            }
            set({ brokers: updated, anyConnected: any_connected, statusLoaded: true, serverIp: res.data.server_ip || null });
            return any_connected;
        } catch {
            // silent — non-critical
            return get().anyConnected;
        }
    },

    /**
     * Save (or update) the user's own app credentials for a broker.
     * Alice Blue/Zerodha: { api_key, api_secret }. Zebu has none.
     */
    saveCredentials: async (broker, fields = {}) => {
        set({ loading: true, error: null });
        try {
            const res = await api.post(`/broker/${broker}/credentials`, fields);
            get()._setBroker(broker, { credentialsConfigured: true });
            set({ loading: false });
            return res.data;
        } catch (err) {
            const msg = err.response?.data?.detail || 'Failed to save credentials';
            set({ loading: false, error: msg });
            throw new Error(msg);
        }
    },

    /**
     * Check whether app credentials are already saved for a broker (masked preview only).
     */
    fetchCredentialsStatus: async (broker) => {
        try {
            const res = await api.get(`/broker/${broker}/credentials`);
            get()._setBroker(broker, {
                credentialsConfigured: Boolean(res.data?.configured),
                apiKeyPreview: res.data?.api_key_preview || null,
            });
            return res.data;
        } catch {
            return { configured: false, api_key_preview: null };
        }
    },

    /**
     * Remove saved broker app credentials (keeps user account and other data).
     */
    clearCredentials: async (broker) => {
        set({ loading: true, error: null });
        try {
            await api.delete(`/broker/${broker}/credentials`);
            get()._setBroker(broker, {
                status: 'disconnected',
                brokerUserId: null,
                tokenExpiry: null,
                credentialsConfigured: false,
                apiKeyPreview: null,
            });
            set({ loading: false });
            get()._refreshAnyConnected();
            try {
                localStorage.removeItem('alphasync_onboarded');
            } catch {
                // ignore
            }
            return { success: true };
        } catch (err) {
            const msg = err.response?.data?.detail || 'Failed to clear credentials';
            set({ loading: false, error: msg });
            throw new Error(msg);
        }
    },
}));
