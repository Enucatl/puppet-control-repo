# Protect Cerebrum's cached workload images before running Docker cleanup.
class profile::cerebrum_docker_prune (
  String[1] $paddle_image,
) {
  file { '/usr/local/sbin/cerebrum-docker-prune':
    ensure => file,
    owner  => 'root',
    group  => 'root',
    mode   => '0755',
    source => 'puppet:///modules/profile/cerebrum-docker-prune',
  }

  systemd::dropin_file { 'retain-paddle.conf':
    unit           => 'docker-prune.service',
    notify_service => false,
    content        => @("UNIT"),
      [Service]
      TimeoutStartSec=30min
      Environment=PADDLE_IMAGE=${paddle_image}
      ExecStart=
      ExecStart=/usr/local/sbin/cerebrum-docker-prune
      | UNIT
    require        => File['/usr/local/sbin/cerebrum-docker-prune'],
  }

  systemd::dropin_file { ['00-prune-boot-delay.conf', 'retain-steam.conf']:
    ensure         => absent,
    unit           => 'docker-prune.service',
    notify_service => false,
    require        => Systemd::Dropin_file['retain-paddle.conf'],
  }
}
