import { afterEach, vi } from "vitest";
import { cleanup } from "@testing-library/react";

// Nothing in a test may reach a server, so the API and Firebase are always stand-ins.
vi.mock("../services/api", () => ({ default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() } }));
vi.mock("../config/firebase", () => ({ auth: { currentUser: null }, default: {} }));
// The coin is an animation with its own checks.
vi.mock("../components/broker/PlugScene", () => ({ default: () => null }));

window.matchMedia = (query) => ({
  matches: false, media: query, addEventListener() {}, removeEventListener() {},
});

afterEach(() => {
  cleanup();
  localStorage.clear();
});
