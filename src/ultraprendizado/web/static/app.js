/* ultraprendizado — interações leves: copiar prompt (tarefas), cronômetro da sessão,
   atalhos de alternativas e cronômetro regressivo do simulado. */
(function () {
  "use strict";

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
          button.textContent = "Copiado!";
        })
        .catch(function () {
          target.focus();
          target.select();
          button.textContent = "Selecione e copie (Ctrl+C)";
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
      var message = "Entregar o simulado agora? Questões em branco contam como erro na nota.";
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
