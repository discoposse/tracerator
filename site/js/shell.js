(function () {
  var trigger = document.querySelector(".cds--header__menu-trigger");
  var header = document.querySelector(".cds--header");
  if (!trigger || !header) return;
  trigger.addEventListener("click", function () {
    var open = header.classList.toggle("cds--header--nav-open");
    trigger.setAttribute("aria-expanded", open ? "true" : "false");
    trigger.setAttribute("aria-label", open ? "Close menu" : "Open menu");
  });
}());
