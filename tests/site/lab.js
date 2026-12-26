var host = document.getElementById('shadowhost');
var sr = host.attachShadow({mode: 'open'});
sr.innerHTML = '<button id="sbtn" type="button">影子按钮</button>';
sr.getElementById('sbtn').addEventListener('click', function () {
  document.getElementById('shadowout').textContent = '已点击影子';
});

document.getElementById('hoverbox').addEventListener('mouseover', function () {
  document.getElementById('hovertip').style.display = 'inline';
});

document.getElementById('fruit').addEventListener('change', function () {
  document.getElementById('fruitout').textContent = this.value;
});

document.getElementById('file').addEventListener('change', function () {
  document.getElementById('fileout').textContent = this.files[0] ? this.files[0].name : '';
});

document.getElementById('btnconfirm').addEventListener('click', function () {
  var ok = confirm('继续吗？');
  document.getElementById('dlgout').textContent = 'confirm:' + ok;
});

document.getElementById('btnprompt').addEventListener('click', function () {
  var v = prompt('输入昵称', '');
  document.getElementById('dlgout').textContent = 'prompt:' + v;
});