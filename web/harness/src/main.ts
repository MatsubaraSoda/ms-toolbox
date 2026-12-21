import "./index.css";

const app = document.querySelector("#app");
if (!app) {
  throw new Error("Missing #app in index.html");
}

app.className = "min-h-dvh bg-background p-8 text-foreground";

const heading = document.createElement("h1");
heading.className = "text-2xl font-semibold tracking-tight";
heading.textContent = "Harness Web UI";
app.append(heading);
