class profile::atlas {
  require profile::common

  Class['freeipa::client'] -> Class['freeipa_users::provision']

  file { [
    '/etc/needrestart/restart.d/sysbox.service',
    '/etc/needrestart/restart.d/sysbox-fs.service',
    '/etc/needrestart/restart.d/sysbox-mgr.service',
  ]:
    ensure => file,
    owner  => 'root',
    group  => 'root',
    mode   => '0755',
    source => 'puppet:///modules/profile/sysbox-reboot-required',
  }

  exec { 'trigger_traefik_reload':
    command     => '/usr/bin/touch /opt/docker/traefik/data/config.yml',
    refreshonly => true,
    subscribe   => Vault_cert['atlas'],
  }
}
