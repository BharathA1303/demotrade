/**
 * Firebase client configuration for PaperTrade.
 *
 * Supply the Firebase web app configuration at build time.
 */
import { initializeApp } from 'firebase/app';
import {
    getAuth,
    GoogleAuthProvider,
    signInWithPopup as fbSignInWithPopup,
    signInWithEmailAndPassword as fbSignInWithEmail,
    createUserWithEmailAndPassword as fbCreateUser,
    signOut as fbSignOut,
    onAuthStateChanged as fbOnAuthStateChanged,
    sendPasswordResetEmail as fbSendPasswordReset,
    sendEmailVerification as fbSendEmailVerification,
    updateProfile as fbUpdateProfile,
} from 'firebase/auth';


const firebaseConfig = {
    apiKey: import.meta.env.VITE_FIREBASE_API_KEY,
    authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN,
    projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID,
    storageBucket: import.meta.env.VITE_FIREBASE_STORAGE_BUCKET,
    messagingSenderId: import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID,
    appId: import.meta.env.VITE_FIREBASE_APP_ID,
};

export const DEMO_MODE = false;

// ══════════════════════════════════════════════════════════════════════════════
// Initialize Firebase
// ══════════════════════════════════════════════════════════════════════════════

const app = initializeApp(firebaseConfig);
const auth = getAuth(app);
const googleProvider = new GoogleAuthProvider();
googleProvider.addScope('email');
googleProvider.addScope('profile');
googleProvider.setCustomParameters({ prompt: 'select_account' });

// ── Re-export real Firebase functions directly ────────────────────────────────

const signInWithPopup = fbSignInWithPopup;
const signInWithEmailAndPassword = fbSignInWithEmail;
const createUserWithEmailAndPassword = fbCreateUser;
const signOut = fbSignOut;
const sendPasswordResetEmail = fbSendPasswordReset;
const sendEmailVerification = fbSendEmailVerification;
const updateProfile = fbUpdateProfile;
const onAuthStateChanged = fbOnAuthStateChanged;

export {
    auth,
    googleProvider,
    signInWithPopup,
    signInWithEmailAndPassword,
    createUserWithEmailAndPassword,
    signOut,
    onAuthStateChanged,
    sendPasswordResetEmail,
    sendEmailVerification,
    updateProfile,
};
export default app;
