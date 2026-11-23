/* Warden crash-report dialog (served by /api/embed/error-page/, loaded by Sentry.showReportDialog()). */
(function () {
  "use strict";
  var cfg = /*WARDEN_CONFIG*/ {};
  var doc = window.document;
  var CLOSED = "__sentry_reportdialog_closed__";
  var previous = doc.getElementById("warden-report-dialog");
  if (previous && previous.parentNode) previous.parentNode.removeChild(previous);

  var host = doc.createElement("div");
  host.id = "warden-report-dialog";
  var root = host.attachShadow ? host.attachShadow({ mode: "open" }) : host;

  function el(tag, attrs, children) {
    var node = doc.createElement(tag);
    var key;
    for (key in attrs || {}) {
      if (Object.prototype.hasOwnProperty.call(attrs, key)) {
        if (key === "text") node.textContent = attrs[key];
        else node.setAttribute(key, attrs[key]);
      }
    }
    (children || []).forEach(function (child) {
      if (child) node.appendChild(child);
    });
    return node;
  }

  var style = el("style", {
    text:
      ":host,*{box-sizing:border-box}[hidden]{display:none!important}" +
      ".backdrop{position:fixed;inset:0;z-index:2147483646;background:rgba(10,10,10,.55);display:flex;" +
      "align-items:center;justify-content:center;padding:16px;font:14px/1.5 Inter,system-ui,-apple-system,'Segoe UI',sans-serif}" +
      ".dialog{background:#fff;color:#111;border-radius:14px;max-width:480px;width:100%;max-height:calc(100vh - 32px);" +
      "overflow:auto;padding:24px;box-shadow:0 20px 60px rgba(0,0,0,.35);border-top:4px solid #00C26F}" +
      "h2{font:600 19px/1.3 'Space Grotesk',Inter,system-ui,sans-serif;margin:0 0 6px}" +
      "p{margin:0 0 4px;color:#4A4A4A}" +
      "form{margin-top:16px;display:grid;gap:12px}" +
      "label{display:grid;gap:4px;font-weight:550;font-size:13px;color:#2A2A2A}" +
      "input,textarea{font:inherit;color:#111;background:#fff;border:1px solid #D1D1D1;border-radius:8px;padding:8px 10px;width:100%}" +
      "textarea{min-height:110px;resize:vertical}" +
      "input:focus,textarea:focus{outline:2px solid #00C26F;outline-offset:1px;border-color:#00A35D}" +
      "[aria-invalid=true]{border-color:#D92D20}" +
      ".err{color:#B42318;font-size:12.5px;font-weight:450}" +
      ".msg{padding:10px 12px;border-radius:8px;font-size:13px}" +
      ".msg.error{background:#FEF3F2;color:#B42318}" +
      ".msg.ok{background:#E6FBF1;color:#003B22}" +
      ".actions{display:flex;justify-content:flex-end;gap:8px;margin-top:4px;flex-wrap:wrap}" +
      "button{font:inherit;font-weight:600;border-radius:8px;padding:8px 14px;cursor:pointer;border:1px solid #D1D1D1;background:#fff;color:#111}" +
      "button.primary{background:#00C26F;border-color:#00C26F;color:#0A0A0A}" +
      "button.primary:hover{background:#00A35D}button:disabled{opacity:.6;cursor:default}" +
      ".brand{margin-top:14px;font-size:11.5px;color:#737373;text-align:right}" +
      "@media (prefers-color-scheme: dark){.dialog{background:#1F1F1F;color:#FAFAFA}p{color:#D1D1D1}" +
      "label{color:#E5E5E5}input,textarea{background:#0A0A0A;color:#FAFAFA;border-color:#4A4A4A}" +
      "button{background:#2A2A2A;color:#FAFAFA;border-color:#4A4A4A}.msg.ok{background:#003B22;color:#E6FBF1}}",
  });

  var t = cfg.text;
  var title = el("h2", { id: "warden-rd-title", text: t.title });
  var nameInput = el("input", { name: "name", type: "text", autocomplete: "name", maxlength: "128", required: "" });
  var emailInput = el("input", { name: "email", type: "email", autocomplete: "email", maxlength: "254", required: "" });
  var comments = el("textarea", { name: "comments", maxlength: "4096", required: "", placeholder: t.commentsPlaceholder });
  nameInput.value = cfg.name || "";
  emailInput.value = cfg.email || "";
  var errors = {};

  function field(label, input, key) {
    errors[key] = el("span", { class: "err", role: "alert" });
    return el("label", {}, [doc.createTextNode(label), input, errors[key]]);
  }

  var message = el("div", { class: "msg", role: "status", hidden: "" });
  var submit = el("button", { type: "submit", class: "primary", text: t.labelSubmit });
  var close = el("button", { type: "button", text: t.labelClose });
  var form = el("form", { novalidate: "" }, [
    field(t.labelName, nameInput, "name"),
    field(t.labelEmail, emailInput, "email"),
    field(t.labelComments, comments, "comments"),
    message,
    el("div", { class: "actions" }, [close, submit]),
  ]);
  var dialog = el(
    "div",
    { class: "dialog", role: "dialog", "aria-modal": "true", "aria-labelledby": "warden-rd-title" },
    [
      title,
      t.subtitle ? el("p", { text: t.subtitle }) : null,
      t.subtitle2 ? el("p", { text: t.subtitle2 }) : null,
      form,
      el("div", { class: "brand", text: "Warden · by Pattern" }),
    ],
  );
  var backdrop = el("div", { class: "backdrop" }, [dialog]);
  root.appendChild(style);
  root.appendChild(backdrop);

  function teardown() {
    if (host.parentNode) host.parentNode.removeChild(host);
    doc.removeEventListener("keydown", onKey, true);
    window.postMessage(CLOSED, "*");
  }
  function onKey(e) {
    if (e.key === "Escape") teardown();
  }
  function show(kind, text) {
    message.className = "msg " + kind;
    message.textContent = text;
    message.hidden = false;
  }
  function setErrors(map) {
    var inputs = { name: nameInput, email: emailInput, comments: comments };
    Object.keys(inputs).forEach(function (key) {
      var msg = (map && map[key]) || "";
      errors[key].textContent = msg;
      if (msg) inputs[key].setAttribute("aria-invalid", "true");
      else inputs[key].removeAttribute("aria-invalid");
    });
  }

  close.addEventListener("click", teardown);
  backdrop.addEventListener("click", function (e) {
    if (e.target === backdrop) teardown();
  });
  doc.addEventListener("keydown", onKey, true);

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    setErrors(null);
    message.hidden = true;
    submit.disabled = true;
    var body =
      "name=" + encodeURIComponent(nameInput.value) +
      "&email=" + encodeURIComponent(emailInput.value) +
      "&comments=" + encodeURIComponent(comments.value);
    var xhr = new XMLHttpRequest();
    xhr.open("POST", cfg.endpoint, true);
    xhr.setRequestHeader("Content-Type", "application/x-www-form-urlencoded");
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) return;
      submit.disabled = false;
      var data = null;
      try {
        data = JSON.parse(xhr.responseText);
      } catch (err) {
        data = null;
      }
      if (xhr.status === 200) {
        form.reset();
        Array.prototype.forEach.call(form.querySelectorAll("label"), function (l) {
          l.hidden = true;
        });
        submit.hidden = true;
        show("ok", t.successMessage);
        close.focus();
      } else if (xhr.status === 400) {
        setErrors(data && data.errors);
        show("error", t.errorFormEntry);
      } else {
        show("error", (xhr.status === 429 && data && data.detail) || t.errorGeneric);
      }
    };
    xhr.send(body);
  });

  (doc.body || doc.documentElement).appendChild(host);
  (nameInput.value ? (emailInput.value ? comments : emailInput) : nameInput).focus();
})();
