/* OPS-01: local video uploads. Shows upload progress and records the duration the browser measures
   (used only when the MP4 header has none). Without JavaScript the form still posts normally. */
(function () {
  "use strict";
  Array.prototype.forEach.call(document.querySelectorAll("[data-local-upload-form]"), function (box) {
    var form = box.querySelector("form");
    var file = box.querySelector("[data-local-video], input[name=media]");
    var duration = box.querySelector("[data-local-duration], input[name=reported_duration]");
    var progress = box.querySelector("[data-local-progress]");
    var status = box.querySelector("[data-local-status]");
    if (!form || !file) { return; }
    var errors = document.createElement("div");
    errors.className = "error-summary";
    errors.setAttribute("role", "alert");
    errors.setAttribute("tabindex", "-1");
    errors.hidden = true;
    form.insertBefore(errors, form.firstChild);
    function showError(message) {
      errors.textContent = message;
      errors.hidden = false;
      errors.focus();
      form.dataset.submitting = "false";
      Array.prototype.forEach.call(form.querySelectorAll("[type=submit]"), function (button) { button.disabled = false; });
      if (status) { status.textContent = ""; }
    }
    var clicked = null;
    form.addEventListener("click", function (event) {
      var button = event.target.closest("button[type=submit], input[type=submit]");
      if (button && button.form === form) { clicked = button; }
    });

    file.addEventListener("change", function () {
      if (!duration || !file.files || !file.files[0] || !window.URL) { return; }
      var probe = document.createElement("video");
      var url = URL.createObjectURL(file.files[0]);
      probe.preload = "metadata";
      function record() {
        if (isFinite(probe.duration) && probe.duration > 0) {
          duration.value = String(Math.round(probe.duration));
          URL.revokeObjectURL(url);
          return true;
        }
        return false;
      }
      probe.addEventListener("loadedmetadata", function () {
        // Files saved by some recorders do not state their length; seeking far ahead makes the
        // browser work it out (durationchange then reports the real value).
        if (!record()) { probe.currentTime = 1e9; }
      });
      probe.addEventListener("durationchange", record);
      probe.addEventListener("error", function () { URL.revokeObjectURL(url); });
      probe.src = url;
    });

    if (!window.FormData || !window.XMLHttpRequest || !progress) { return; }
    form.addEventListener("submit", function (event) {
      if (!file.files || !file.files.length || (form.checkValidity && !form.checkValidity())) { return; }
      event.preventDefault();
      if (form.dataset.submitting === "true") { return; }
      form.dataset.submitting = "true";
      errors.hidden = true;
      var data = new FormData(form);
      var submitter = event.submitter || clicked;
      if (submitter && submitter.name) { data.append(submitter.name, submitter.value); }
      var request = new XMLHttpRequest();
      var buttons = form.querySelectorAll("[type=submit]");
      Array.prototype.forEach.call(buttons, function (button) { button.disabled = true; });
      progress.hidden = false;
      request.upload.addEventListener("progress", function (e) {
        if (!e.lengthComputable) { return; }
        var percent = Math.round((e.loaded / e.total) * 100);
        progress.value = percent;
        if (status) { status.textContent = (status.getAttribute("data-uploading") || "").replace("{percent}", percent + "%"); }
        if (percent >= 100 && status) { status.textContent = status.getAttribute("data-processing") || ""; }
      });
      request.addEventListener("load", function () {
        var result = null;
        try { result = JSON.parse(request.responseText); } catch (error) { /* HTTP fallback below */ }
        if (request.status >= 200 && request.status < 300 && result && result.redirect) {
          window.location.assign(result.redirect); return;
        }
        var messages = [];
        if (result && result.errors) {
          Object.keys(result.errors).forEach(function (field) {
            result.errors[field].forEach(function (error) { messages.push(error.message); });
          });
        }
        if (!messages.length && request.responseText) {
          var page = new DOMParser().parseFromString(request.responseText, "text/html");
          Array.prototype.forEach.call(page.querySelectorAll(".error-summary, .errorlist"), function (item) {
            messages.push(item.textContent.trim());
          });
        }
        showError(messages.join("\n") || "Upload failed (HTTP " + request.status + "). " +
          (request.status === 413 ? "The server rejected the file size. " : "") +
          "Your selected file is still available. Check the server response and retry.");
      });
      function failed() { showError((status && status.getAttribute("data-failed")) || "The upload stopped. Check your connection and try again."); }
      request.addEventListener("error", failed);
      request.addEventListener("abort", failed);
      request.addEventListener("timeout", failed);
      request.open("POST", form.getAttribute("action") || window.location.href);
      request.setRequestHeader("X-Requested-With", "XMLHttpRequest");
      request.send(data);
    });
  });
}());
