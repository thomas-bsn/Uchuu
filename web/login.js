document.getElementById("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  const error = document.getElementById("login-error");
  button.disabled = true;
  error.textContent = "";
  try {
    const response = await fetch("/admin/login", {
      method: "POST",
      headers: { "X-Uchuu": "1", "Content-Type": "application/json" },
      body: JSON.stringify({ password: document.getElementById("password").value }),
    });
    if (response.ok) return location.reload();
    error.textContent = "Mot de passe incorrect.";
  } catch {
    error.textContent = "Le bot ne répond pas. Vérifie qu'il tourne, puis réessaie.";
  }
  button.disabled = false;
});
