// Must stay the first import: it declares the cascade layer order before any feature CSS.
import "./styles/app.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";

async function boot() {
  // Dev-only in-memory API. Statically eliminated from builds without VITE_MOCK=1.
  if (import.meta.env.VITE_MOCK === "1") {
    const { installMock } = await import("./mock");
    installMock();
  }
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

void boot();
