document.getElementById('login').addEventListener('click', function () {
  var u = document.getElementById('username').value;
  var p = document.getElementById('password').value;
  if (!u || !p) {
    document.getElementById('msg').textContent = '请输入用户名和密码';
    return;
  }
  document.getElementById('msg').textContent = '已登录: ' + u;
  localStorage.setItem('bk_user', u);
  document.cookie = 'bk_sid=abc123; path=/';
});