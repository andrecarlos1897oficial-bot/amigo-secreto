/* Interações progressivas do Amigo Secreto */

document.addEventListener("DOMContentLoaded", () => {
  // 1. Copiar link individual para a área de transferência
  document.querySelectorAll("[data-copy-url]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const url = btn.getAttribute("data-copy-url");
      if (!url) return;
      const originalText = btn.textContent;
      try {
        await navigator.clipboard.writeText(url);
        btn.textContent = "Link copiado";
      } catch {
        const input = document.createElement("input");
        input.value = url;
        document.body.appendChild(input);
        input.select();
        document.execCommand("copy");
        document.body.removeChild(input);
        btn.textContent = "Link copiado";
      }
      setTimeout(() => {
        btn.textContent = originalText;
      }, 1800);
    });
  });

  // 2. Alternar edição inline de participantes e painéis colapsáveis
  document.querySelectorAll("[data-toggle-edit], [data-toggle-panel]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId =
        btn.getAttribute("data-toggle-edit") || btn.getAttribute("data-toggle-panel");
      const panel = targetId ? document.getElementById(targetId) : null;
      if (!panel) return;
      const willShow = panel.hidden;
      panel.hidden = !willShow;
      if (willShow) {
        const input = panel.querySelector("input, select");
        if (input) input.focus();
      }
    });
  });

  // 3. Confirmação para ações destrutivas ou novo sorteio
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      const message = form.getAttribute("data-confirm");
      if (message && !window.confirm(message)) {
        event.preventDefault();
      }
    });
  });

  // 4. Fluxo de revelação por link secreto individual
  const revealBtn = document.getElementById("btn-open-reveal");
  const hideBtn = document.getElementById("btn-hide-reveal");
  const shield = document.getElementById("reveal-shield");
  const result = document.getElementById("reveal-result");
  const errorBox = document.getElementById("reveal-error");

  if (revealBtn && shield && result) {
    revealBtn.addEventListener("click", async () => {
      const token = revealBtn.getAttribute("data-reveal-token");
      if (!token) return;
      revealBtn.disabled = true;
      revealBtn.textContent = "Abrindo...";
      if (errorBox) errorBox.hidden = true;

      try {
        const response = await fetch(`/api/revelar/${encodeURIComponent(token)}`, {
          method: "POST",
          headers: { Accept: "application/json" },
        });
        const data = await response.json();
        if (!response.ok) {
          throw new Error(data.error || "Não foi possível abrir o sorteio.");
        }

        const targetName = document.getElementById("reveal-target-name");
        const wishlistWrap = document.getElementById("reveal-wishlist-wrap");
        const wishlistText = document.getElementById("reveal-wishlist-text");
        if (targetName) targetName.textContent = data.receiver_name;
        if (wishlistWrap && wishlistText) {
          if (data.receiver_wishlist) {
            wishlistText.textContent = data.receiver_wishlist;
            wishlistWrap.hidden = false;
          } else {
            wishlistText.textContent = "Nenhuma dica de presente informada.";
            wishlistWrap.hidden = false;
          }
        }

        shield.hidden = true;
        result.hidden = false;
      } catch (err) {
        if (errorBox) {
          errorBox.textContent = err.message;
          errorBox.hidden = false;
        }
      } finally {
        revealBtn.disabled = false;
        revealBtn.textContent = "Abrir meu sorteio";
      }
    });

    if (hideBtn) {
      hideBtn.addEventListener("click", () => {
        result.hidden = true;
        shield.hidden = false;
      });
    }
  }

  // 5. Fluxo do modo presencial ("Passe o aparelho")
  const overlay = document.getElementById("presencial-overlay");
  if (overlay) {
    const pShield = document.getElementById("p-shield");
    const pResult = document.getElementById("p-result");
    const pPassName = document.getElementById("p-pass-name");
    const pConfirmBtn = document.getElementById("p-confirm-btn");
    const pCancelBtn = document.getElementById("p-cancel-btn");
    const pDoneBtn = document.getElementById("p-done-btn");
    const pTargetName = document.getElementById("p-target-name");
    const pWishlistText = document.getElementById("p-wishlist-text");
    const pError = document.getElementById("p-error");
    const progressEl = document.getElementById("presencial-progress");

    let activeToken = null;
    let activeTile = null;

    const closeOverlay = () => {
      overlay.hidden = true;
      pShield.hidden = false;
      pResult.hidden = true;
      if (pError) pError.hidden = true;
      activeToken = null;
      activeTile = null;
    };

    document.querySelectorAll("[data-person-token]").forEach((tile) => {
      tile.addEventListener("click", () => {
        activeToken = tile.getAttribute("data-person-token");
        activeTile = tile;
        const name = tile.getAttribute("data-person-name") || "";
        if (pPassName) pPassName.textContent = name;
        if (pConfirmBtn) pConfirmBtn.textContent = `Sou ${name}, ver meu amigo secreto`;
        pShield.hidden = false;
        pResult.hidden = true;
        if (pError) pError.hidden = true;
        overlay.hidden = false;
      });
    });

    if (pCancelBtn) {
      pCancelBtn.addEventListener("click", closeOverlay);
    }

    if (pDoneBtn) {
      pDoneBtn.addEventListener("click", closeOverlay);
    }

    overlay.addEventListener("click", (event) => {
      if (event.target === overlay && pResult.hidden) {
        closeOverlay();
      }
    });

    if (pConfirmBtn) {
      pConfirmBtn.addEventListener("click", async () => {
        if (!activeToken) return;
        pConfirmBtn.disabled = true;
        if (pError) pError.hidden = true;

        try {
          const response = await fetch(`/api/revelar/${encodeURIComponent(activeToken)}`, {
            method: "POST",
            headers: { Accept: "application/json" },
          });
          const data = await response.json();
          if (!response.ok) {
            throw new Error(data.error || "Não foi possível revelar o sorteio.");
          }

          if (pTargetName) pTargetName.textContent = data.receiver_name;
          if (pWishlistText) {
            pWishlistText.textContent =
              data.receiver_wishlist || "Nenhuma dica de presente informada.";
          }

          // Atualiza o status no cartão do participante
          if (activeTile && activeTile.getAttribute("data-viewed") !== "1") {
            activeTile.setAttribute("data-viewed", "1");
            const badge = activeTile.querySelector(".status-pill");
            if (badge) {
              badge.textContent = "Já revelou";
              badge.classList.add("nav-pill-active");
            }
            if (progressEl) {
              const total = document.querySelectorAll("[data-person-token]").length;
              const viewed = document.querySelectorAll("[data-person-token][data-viewed='1']").length;
              progressEl.textContent = `${viewed} de ${total} já revelaram`;
            }
          }

          pShield.hidden = true;
          pResult.hidden = false;
        } catch (err) {
          if (pError) {
            pError.textContent = err.message;
            pError.hidden = false;
          }
        } finally {
          pConfirmBtn.disabled = false;
        }
      });
    }
  }
});
