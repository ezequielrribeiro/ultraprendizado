/* ultraprendizado — interações leves: copiar prompt (tarefas), cronômetro da sessão,
   atalhos de alternativas, seletor de idioma, campos por provedor, confirmação de
   exclusão, mensagens de andamento de IA e cronômetro regressivo do simulado. */
(function () {
  "use strict";

  var body = document.body;
  function bodyMsg(name, fallback) {
    return (body && body.getAttribute(name)) || fallback;
  }
  function normalizeText(value) {
    var text = String(value || "");
    if (typeof text.normalize === "function") {
      text = text.normalize("NFC");
    }
    return text
      .trim()
      .replace(/\s+/g, " ")
      .toLowerCase();
  }

  function pad(n) {
    return String(n).padStart(2, "0");
  }

  function formatClock(totalSeconds) {
    var s = Math.max(0, Math.floor(totalSeconds));
    var h = Math.floor(s / 3600);
    var m = Math.floor((s % 3600) / 60);
    var sec = s % 60;
    return h > 0 ? h + ":" + pad(m) + ":" + pad(sec) : pad(m) + ":" + pad(sec);
  }

  // --- Seletor de idioma ---------------------------------------------------
  document.querySelectorAll("[data-auto-submit]").forEach(function (field) {
    field.addEventListener("change", function () {
      if (field.form) field.form.submit();
    });
  });

  // --- Campos de configurações conforme o provedor de IA -------------------
  var providerSelect = document.querySelector("[data-provider-select]");
  function syncProviderFields() {
    if (!providerSelect) return;
    var provider = providerSelect.value;
    document.querySelectorAll("[data-provider-panel]").forEach(function (panel) {
      panel.hidden = panel.getAttribute("data-provider-panel") !== provider;
    });
    document.querySelectorAll("[data-provider-group]").forEach(function (group) {
      var allowed = (group.getAttribute("data-provider-group") || "").split(/\s+/);
      var active = allowed.indexOf(provider) !== -1;
      group.hidden = !active;
      group.querySelectorAll("input, select, textarea, button").forEach(function (field) {
        if (field === providerSelect) return;
        field.disabled = !active;
      });
    });
    document.querySelectorAll("[data-required-for]").forEach(function (field) {
      var requiredFor = (field.getAttribute("data-required-for") || "").split(/\s+/);
      field.required = requiredFor.indexOf(provider) !== -1;
    });
  }
  if (providerSelect) {
    providerSelect.addEventListener("change", syncProviderFields);
    syncProviderFields();
  }

  // --- Confirmação de exclusão de curso (título exato) ---------------------
  var deleteForm = document.querySelector("[data-delete-form]");
  if (deleteForm) {
    var confirmInput = deleteForm.querySelector("[data-course-title]");
    var deleteSubmit = deleteForm.querySelector("[data-delete-submit]");
    var deleteStatus = deleteForm.querySelector("[data-delete-status]");
    if (confirmInput && deleteSubmit) {
      var expectedTitle = normalizeText(confirmInput.getAttribute("data-course-title"));
      var emptyMsg = deleteForm.getAttribute("data-msg-empty") || "";
      var mismatchMsg = deleteForm.getAttribute("data-msg-mismatch") || "";
      var matchMsg = deleteForm.getAttribute("data-msg-match") || "";
      var syncDeleteButton = function () {
        var typed = normalizeText(confirmInput.value);
        var matches = Boolean(typed) && typed === expectedTitle;
        deleteSubmit.disabled = !matches;
        if (deleteStatus) {
          deleteStatus.classList.remove("is-error", "is-ok");
          if (!typed) {
            deleteStatus.textContent = emptyMsg;
          } else if (matches) {
            deleteStatus.textContent = matchMsg;
            deleteStatus.classList.add("is-ok");
          } else {
            deleteStatus.textContent = mismatchMsg;
            deleteStatus.classList.add("is-error");
          }
        }
      };
      confirmInput.addEventListener("input", syncDeleteButton);
      confirmInput.addEventListener("change", syncDeleteButton);
      syncDeleteButton();
    }
  }

  // --- Mensagens de andamento nas chamadas ao modelo -----------------------
  var progressOverlay = document.getElementById("progress-overlay");
  var progressText = progressOverlay ? progressOverlay.querySelector("[data-progress-text]") : null;
  function clearProgress() {
    if (progressOverlay) progressOverlay.hidden = true;
    document.body.classList.remove("has-progress");
    document.querySelectorAll("form[data-submitting]").forEach(function (form) {
      delete form.dataset.submitting;
      form.classList.remove("is-submitting");
    });
  }
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.dataset.submitting === "1") {
        event.preventDefault();
        return;
      }
      var submitter = event.submitter || null;
      var message =
        (submitter && submitter.getAttribute("data-progress")) || form.getAttribute("data-progress");
      if (!message) return;
      form.dataset.submitting = "1";
      form.classList.add("is-submitting");
      if (progressOverlay && progressText) {
        progressText.textContent = message;
        progressOverlay.hidden = false;
      }
      document.body.classList.add("has-progress");
    });
  });
  window.addEventListener("pageshow", clearProgress);

  // --- Copiar prompt ------------------------------------------------------
  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.left = "-9999px";
      document.body.appendChild(area);
      area.select();
      try {
        document.execCommand("copy");
        resolve();
      } catch (err) {
        reject(err);
      } finally {
        document.body.removeChild(area);
      }
    });
  }

  document.querySelectorAll("[data-copy-target]").forEach(function (button) {
    button.addEventListener("click", function () {
      var target = document.querySelector(button.getAttribute("data-copy-target"));
      if (!target) return;
      var value = target.value !== undefined ? target.value : target.textContent;
      var original = button.textContent;
      copyText(value)
        .then(function () {
          button.textContent = bodyMsg("data-msg-copied", "Copiado!");
        })
        .catch(function () {
          target.focus();
          target.select();
          button.textContent = bodyMsg("data-msg-copy-fallback", "Selecione e copie (Ctrl+C)");
        })
        .finally(function () {
          setTimeout(function () {
            button.textContent = original;
          }, 1800);
        });
    });
  });

  // --- Cronômetro da sessão ----------------------------------------------
  var timerEl = document.querySelector("[data-timer]");
  var startedAt = Date.now();
  if (timerEl) {
    var tick = function () {
      timerEl.textContent = formatClock((Date.now() - startedAt) / 1000);
    };
    tick();
    setInterval(tick, 1000);
  }
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      var elapsed = ((Date.now() - startedAt) / 1000).toFixed(1);
      form.querySelectorAll(".js-elapsed").forEach(function (input) {
        input.value = elapsed;
      });
    });
  });

  // --- Atalhos de alternativas na sessão (1-9 marca; Enter confirma) -----
  var answerForm = document.getElementById("answer-form");
  if (answerForm) {
    document.addEventListener("keydown", function (event) {
      var target = event.target;
      var tag = target && target.tagName ? target.tagName.toLowerCase() : "";
      if (tag === "textarea" || tag === "select" || (tag === "input" && target.type === "text")) return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === "Enter") {
        if (tag === "button" || tag === "a") return;
        event.preventDefault();
        if (typeof answerForm.requestSubmit === "function") answerForm.requestSubmit();
        return;
      }
      if (!/^[1-9]$/.test(event.key)) return;
      var input = answerForm.querySelector('input[data-option-key="' + event.key + '"]');
      if (!input) return;
      event.preventDefault();
      input.click();
    });
  }

  // --- Simulado: confirmação de entrega e cronômetro regressivo -----------
  var examForm = document.querySelector("[data-exam-form]");
  var countdown = document.getElementById("exam-countdown");
  var autoSubmitting = false;

  document.querySelectorAll("[data-confirm]").forEach(function (button) {
    button.addEventListener("click", function (event) {
      if (autoSubmitting) return;
      if (!window.confirm(button.getAttribute("data-confirm"))) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    });
  });

  if (examForm) {
    examForm.addEventListener("submit", function (event) {
      if (autoSubmitting) return;
      var message = bodyMsg(
        "data-msg-exam-confirm",
        "Entregar o simulado agora? Questões em branco contam como erro na nota."
      );
      if (!window.confirm(message)) {
        event.preventDefault();
      }
    });
  }

  if (countdown && examForm) {
    var remaining = parseInt(countdown.getAttribute("data-remaining") || "0", 10);
    if (!isFinite(remaining)) remaining = 0;
    var deadline = Date.now() + remaining * 1000;

    var render = function () {
      var left = Math.max(0, Math.round((deadline - Date.now()) / 1000));
      countdown.textContent = formatClock(left);
      countdown.classList.toggle("urgent", left <= 60);
      return left;
    };

    var interval = setInterval(function () {
      var left = render();
      if (left <= 0) {
        clearInterval(interval);
        autoSubmitting = true;
        examForm.submit();
      }
    }, 1000);
    render();

    // Atualiza o horário a cada segundo e também recalcula se a aba voltar do sono.
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) render();
    });
  }
})();
