document.getElementById('framebtn').addEventListener('click', function () {
  window.parent.document.getElementById('fmsg').textContent = 'iframe 已点击';
});