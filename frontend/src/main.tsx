import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { followSuiteTheme, setHubOrigin } from "./suite/theme";
// Brand foundation, vendored from github.com/Amy-WorkspAIce/brand: fonts, then tokens.
import "./brand/fonts/fonts.css";
import "./brand/tokens.css";
import "./styles.css";

// The hub is its own hub: the theme comes from its own /api/theme.
setHubOrigin(window.location.origin);
followSuiteTheme("hub");

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
