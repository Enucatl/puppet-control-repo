class profile::chatgpt {
  ensure_packages(['ca-certificates', 'curl'])

  exec { 'install-chatgpt':
    command     => @(INSTALL),
      set -eu
      workdir=$(/usr/bin/mktemp -d)
      trap '/usr/bin/rm -rf -- "$workdir"' EXIT
      /usr/bin/chmod 0755 "$workdir"
      /usr/bin/curl --fail --silent --show-error --location --proto '=https' --max-time 600 \
        --output "$workdir/chatgpt_amd64.deb" \
        https://persistent.oaistatic.com/codex-app-prod/linux/deb/latest/chatgpt_amd64.deb
      DEBIAN_FRONTEND=noninteractive /usr/bin/apt-get -y install "$workdir/chatgpt_amd64.deb"
      | INSTALL
    unless      => '/usr/bin/dpkg-query -W -f=\'${Status}\' chatgpt | /usr/bin/grep -q " ok installed$"',
    provider    => shell,
    environment => ['LC_ALL=C'],
    timeout     => 900,
    require     => [Class['apt::update'], Package['ca-certificates'], Package['curl']],
  }
}
