// UX convenience only: the server enforces the real 1 GB limit (Flask MAX_CONTENT_LENGTH).
(function () {
  var form = document.getElementById("upload-form");
  if (!form) return;
  var input = document.getElementById("file-input");
  var errorBox = document.getElementById("upload-error");
  var maxBytes = parseInt(form.dataset.maxBytes, 10) || 1073741824;

  function problem(file) {
    if (!file) return "Choose a file first.";
    if (file.size === 0) return "This file is empty.";
    if (file.size > maxBytes) return "File is " + (file.size / 1073741824).toFixed(2) + " GiB; the limit is 1 GiB.";
    return "";
  }
  function show(message) {
    errorBox.textContent = message;
    errorBox.hidden = !message;
  }
  input.addEventListener("change", function () {
    var message = problem(input.files[0]);
    show(message);
    if (message && input.files[0]) input.value = "";
  });
  form.addEventListener("submit", function (event) {
    var message = problem(input.files[0]);
    if (message) { event.preventDefault(); show(message); }
  });
})();
