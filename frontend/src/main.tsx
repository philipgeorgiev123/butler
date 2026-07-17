import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import Debug from "./Debug";
import "./App.css";

const path = window.location.pathname.replace(/\/+$/, "") || "/";
const Page = path === "/debug" ? Debug : App;

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Page />
  </StrictMode>,
);
