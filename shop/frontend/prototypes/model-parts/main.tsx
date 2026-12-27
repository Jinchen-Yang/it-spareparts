import { createRoot } from "react-dom/client";
import { tokenCssVariables } from "../../src/tokens";
import App from "./App";
import "./workbench.css";
import "./editors.css";

for (const [key, value] of Object.entries(tokenCssVariables)) {
  document.documentElement.style.setProperty(key, value);
}
createRoot(document.getElementById("root")!).render(<App />);
