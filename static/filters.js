// Filter drop-downs apply as soon as a choice is made, so no extra button is
// needed. Without JavaScript the hidden "Apply" button still submits the form.
document.querySelectorAll("select[data-autosubmit]").forEach(function (select) {
  select.addEventListener("change", function () {
    select.form.requestSubmit();
  });
});
