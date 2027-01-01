import React, { useState } from "react";
import { api, setTokens } from "../api.js";

export default function Login({ onLogin }) {
  const [email, setEmail] = useState("demo@cortex.local");
  const [password, setPassword] = useState("");
  const [mode, setMode] = useState("login");
  const [error, setError] = useState("");

  async function submit(e) {
    e.preventDefault();
    setError("");
    try {
      if (mode === "register") {
        await api("/auth/register", { method: "POST", body: { email, password } });
      }
      const tokens = await api("/auth/login", { method: "POST", body: { email, password } });
      setTokens(tokens);
      onLogin();
    } catch (err) {
      setError(err.message);
    }
  }

  return (
    <div className="login">
      <form onSubmit={submit}>
        <div className="login-brand">
          <span className="brand-mark" aria-hidden="true">C</span>
          <span>Cortex</span>
        </div>
        <div className="login-intro">
          <h1>{mode === "login" ? "Welcome back" : "Create your account"}</h1>
          <p>Your knowledge, ready when you need it.</p>
        </div>
        <label htmlFor="login-email">Email address</label>
        <input
          id="login-email"
          type="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="you@company.com"
          autoComplete="email"
        />
        <label htmlFor="login-password">Password</label>
        <input
          id="login-password"
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Enter your password"
          autoComplete={mode === "login" ? "current-password" : "new-password"}
        />
        {error && <div className="error">{error}</div>}
        <button type="submit">{mode === "login" ? "Sign in" : "Create account"}</button>
        <button type="button" className="login-switch" onClick={() => setMode(mode === "login" ? "register" : "login")}>
          {mode === "login" ? "Need an account?" : "Have an account?"}
        </button>
      </form>
    </div>
  );
}
