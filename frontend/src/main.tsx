import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { followSuiteTheme, setHubOrigin } from "@amy-workspaice/suite/theme";
import "./brand/fonts/fonts.css";
import "./brand/tokens.css";
import "./styles.css";

setHubOrigin(window.location.origin);
followSuiteTheme("hub");

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
