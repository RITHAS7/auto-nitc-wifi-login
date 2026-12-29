#!/usr/bin/perl
# Tests for mac/nitc-wifi: helpers, every mock-portal scenario, and a full
# install / run / status / uninstall against fake macOS commands.
#
#   perl mac/tests/run-tests.pl
#
# Needs Perl, curl and Python 3 (for mac/tests/mock_portal.py). Runs on macOS
# and Linux and never touches the real Keychain, Wi-Fi settings or launchd.

use strict;
use warnings;
no warnings 'once';
use Cwd ();
use File::Basename ();
use File::Temp ();
use IO::Socket::INET ();
use Test::More;

my $mac = Cwd::abs_path(File::Basename::dirname(__FILE__) . '/..');
my $home = File::Temp->newdir;
$ENV{HOME} = "$home";
require "$mac/nitc-wifi";

$NitcWifi::VERIFY_WAIT = 0.05;
# Fake loopback tests on Linux: bind curl to the loopback address because
# binding to an interface name there makes localhost requests time out.
$NitcWifi::INTERFACE = '127.0.0.1' if $^O ne 'darwin';
my ($USER, $PASS) = ('nitcuser', 'S3cret!& pass');

# --- Mock portal -----------------------------------------------------------

my $probe_socket = IO::Socket::INET->new(Listen => 1, LocalAddr => '127.0.0.1') or die "no free port: $!";
my $port = $probe_socket->sockport;
close $probe_socket;
my $portal_pid = fork;
die "fork: $!" unless defined $portal_pid;
if (!$portal_pid) {
    open STDOUT, '>', '/dev/null';
    exec 'python3', "$mac/tests/mock_portal.py", '--port', $port or die "python3: $!";
}
END { my $status = $?; kill 'TERM', $portal_pid if $portal_pid; $? = $status }
my $base = "http://127.0.0.1:$port";
for (1 .. 100) {
    last if NitcWifi::http_request(url => "$base/reset")->{ok};
    select undef, undef, undef, 0.1;
}
sub reset_portal { NitcWifi::http_request(url => "$base/reset")->{ok} or die 'mock portal is not reachable' }
sub get { NitcWifi::http_request(url => "$base$_[0]")->{body} }

# --- Allowlist and URLs ----------------------------------------------------

my $private = { private => 1 };
my $strict = { private => 0, hosts => ['172.20.28.1'] };
ok(NitcWifi::host_allowed($_, $private), "allowed on the NITC network: $_")
    for qw(10.0.0.1 172.16.0.1 172.31.255.255 192.168.1.1 127.0.0.1 169.254.1.1 nitc.ac.in portal.NITC.ac.in);
ok(!NitcWifi::host_allowed($_, $private), "never allowed: '$_'")
    for '', qw(8.8.8.8 172.32.0.1 172.15.0.1 10.0.0.256 010.0.0.1 10.1 evilnitc.ac.in nitc.ac.in.evil.com), "10.0.0.1\n";
ok(NitcWifi::host_allowed($_, $strict), "allowed when the network name is hidden: $_") for qw(172.20.28.1 nitc.ac.in);
ok(!NitcWifi::host_allowed($_, $strict), "refused when the network name is hidden: $_") for qw(192.168.1.1 10.0.0.1 172.20.28.2);

is(NitcWifi::url_host($_), undef, "rejected URL: $_")
    for 'http://10.0.0.1@evil.com/', 'http://10.0.0.1\\@evil.com/', 'http://evil.com\\.nitc.ac.in/', 'ftp://10.0.0.1/', 'file:///etc/passwd';
is(NitcWifi::parse_url(qq{http://10.0.0.1/a"\noutput = "x})->{url}, 'http://10.0.0.1/a%22%0Aoutput%20=%20%22x', 'URL cannot inject curl options');
my @urls = (
    [ 'login.php', 'http://10.0.0.1:8002/a/login.php' ], [ '/x?y=1', 'http://10.0.0.1:8002/x?y=1' ],
    [ '../b/./c', 'http://10.0.0.1:8002/b/c' ], [ '?z=2', 'http://10.0.0.1:8002/a/index.php?z=2' ],
    [ '//10.0.0.2/q', 'http://10.0.0.2/q' ], [ '', 'http://10.0.0.1:8002/a/index.php?zone=h' ],
);
is(NitcWifi::resolve_url('http://10.0.0.1:8002/a/index.php?zone=h', $_->[0]), $_->[1], "resolve '$_->[0]'") for @urls;

# --- HTML ------------------------------------------------------------------

my ($form) = NitcWifi::html_forms(q{
    <script>var s = '<form><input type="password" name="fake"></form>';</script>
    <form method=POST action='/go?a=1&amp;b=2'>
      <input type=hidden name=zone value="h&quot;x"><input name=email><input type=password name=pw>
      <input type=checkbox name=remember><input type=checkbox name=terms checked>
      <input type=submit name=cancel value=Cancel><button name=ok><b>Sign</b> in</button>
    </form>}, 'http://10.0.0.1/');
is($form->{action}, 'http://10.0.0.1/go?a=1&b=2', 'form action is decoded and resolved');
is(NitcWifi::form_body($form, 'me@x', "p&\"%\xc3\xa9"), 'zone=h%22x&email=me%40x&pw=p%26%22%25%C3%A9&terms=on&ok=Sign%20in', 'form is filled');
is(NitcWifi::html_redirect('<meta http-equiv="refresh" content="0; url=/next">', 'http://10.0.0.1/'), 'http://10.0.0.1/next', 'meta refresh');
is(NitcWifi::html_redirect('<script>if (location == "x") {}</script>', 'http://10.0.0.1/'), undef, 'comparison is not a redirect');
is(NitcWifi::html_redirect('<a href="http://10.255.255.1:1000/fgtauth?00aa11">x</a>', 'http://example.com/'), 'http://10.255.255.1:1000/fgtauth?00aa11', 'FortiGate link');
ok(NitcWifi::is_login_failure('<p>Invalid&nbsp;<b>username</b> or password</p>'), 'failure text');
ok(!NitcWifi::is_login_failure('<script>"invalid password"</script>Welcome'), 'failure text in a script is ignored');

# --- Portal scenarios ------------------------------------------------------

sub config_for {
    my ($name, %extra) = @_;
    return { %NitcWifi::DEFAULTS, ProbeUrl => "$base/$name/generate_204", ProbeIpUrl => 'http://127.0.0.1:1/',
        PortalUrl => 'http://127.0.0.1:1/none', %extra };
}

my %scenario = (
    pfsense => '/pfsense/index.php?zone=hostelzone', cookie => '/cookie/index.php?zone=hostelzone',
    js => '/js/portal.php', interstitial => '/interstitial/terms.php', sophos => '/sophos/httpclient.html',
    pfsense_logout => '/pfsense_logout/index.php?zone=hostelzone', referer => '/referer/login.php',
    fortigate => '/fortigate/fgtauth?0a0b1c2d',
);
for my $name (sort keys %scenario) {
    reset_portal();
    my $config = config_for($name);
    my $before = NitcWifi::probe($config);
    is("$before->{status} $before->{portal}", "Captive $base$scenario{$name}", "$name: captive before");
    my $login = NitcWifi::portal_login($before->{portal}, $USER, $PASS, $config, $private);
    ok($login->{success}, "$name: signed in") or diag $login->{message};
    is(NitcWifi::probe($config)->{status}, 'Online', "$name: online after");
    is(get('/pfsense_logout/stats'), "logout_posts=0\nexpect_header=\n", 'logout form was not submitted, no Expect header')
        if $name eq 'pfsense_logout';
    is(get('/referer/stats'), "referer=$base/referer/login.php\n", 'Referer does not carry the credentials')
        if $name eq 'referer';
}

reset_portal();
for my $name (qw(pfsense interstitial sophos fortigate fail)) {
    my $config = config_for($name);
    my $login = NitcWifi::portal_login($base . ($scenario{$name} || '/fail/index.php'), $USER, 'wrong', $config, $private);
    is($login->{message}, 'Portal rejected the credentials.', "$name: wrong password is reported");
    is(NitcWifi::probe($config)->{status}, 'Captive', "$name: still captive");
}

my $fallback = config_for('fallback', PortalUrl => "$base/fallback/index.php?zone=hostelzone");
ok(NitcWifi::portal_login("$base/fallback/splash", $USER, $PASS, $fallback, $private)->{success}, 'fallback: pfSense POST');

# --- HTTPS portal with a self-signed certificate ---------------------------

# Forwards HTTPS to the mock portal. Returns (origin, pid).
sub https_portal {
    my ($name) = @_;
    system('openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', "/CN=$name",
        '-keyout', "$home/$name.key", '-out', "$home/$name.crt", '-batch') == 0 or die 'openssl failed';
    my $code = q{
import http.client, http.server, ssl, sys
class H(http.server.BaseHTTPRequestHandler):
    def go(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        c = http.client.HTTPConnection('127.0.0.1', int(sys.argv[1]))
        c.request(self.command, self.path, body, {'Content-Type': 'application/x-www-form-urlencoded'})
        r = c.getresponse(); data = r.read()
        self.send_response(r.status)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers(); self.wfile.write(data)
    do_GET = do_POST = go
    def log_message(self, *a): pass
s = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
t = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); t.load_cert_chain(sys.argv[2] + '.crt', sys.argv[2] + '.key')
s.socket = t.wrap_socket(s.socket, server_side=True)
print(s.server_address[1], flush=True); s.serve_forever()
};
    my $pid = open my $out, '-|', 'python3', '-c', $code, $port, "$home/$name" or die "python3: $!";
    chomp(my $https_port = <$out>);
    push @main::servers, [ $pid, $out ];
    return "https://127.0.0.1:$https_port";
}
END { my $status = $?; kill 'TERM', $_->[0] for @main::servers; $? = $status }

$NitcWifi::CMD{openssl} = '/usr/bin/openssl';
my ($real, $evil) = (https_portal('real'), https_portal('evil'));
my $real_pin = NitcWifi::certificate_pin("$real/x", 5);
SKIP: {
    skip 'this curl cannot show certificates', 1 if $real_pin eq '';
    like($real_pin, qr{^sha256//.{43}=$}, 'https: certificate fingerprint');
    my $config = config_for('fortigate', PortalUrl => "$base/fallback/index.php");
    my $path = '/fortigate/fgtauth?0a0b1c2d';
    my $pinned = { private => 1, pins => { '127.0.0.1' => $real_pin } };
    reset_portal();
    my $login = NitcWifi::portal_login("$real$path", $USER, $PASS, $config, $private);
    ok($login->{success}, 'https: signs in although the certificate is self-signed');
    is($login->{login}{pin}, $real_pin, 'https: reports the certificate to remember');
    reset_portal();
    ok(NitcWifi::portal_login("$real$path", $USER, $PASS, $config, $pinned)->{success}, 'https: remembered certificate');
    for ([ $evil, 'another certificate' ], [ $base, 'plain HTTP' ]) {
        reset_portal();
        my $refused = NitcWifi::portal_login("$_->[0]$path", $USER, $PASS, $config, $pinned);
        like($refused->{message}, qr/^Password not sent/, "https: refuses $_->[1]");
        is($refused->{changed}, '127.0.0.1', "https: reports the change for $_->[1]");
        is(NitcWifi::probe($config)->{status}, 'Captive', "https: nothing sent with $_->[1]");
    }
}

is(NitcWifi::probe(config_for('online'))->{status}, 'Online', 'online: 204');
is(NitcWifi::probe(config_for('x', ProbeUrl => 'http://127.0.0.1:1/', ProbeIpUrl => "$base/online/"))->{status}, 'Online', 'second probe URL is used');
is(NitcWifi::probe(config_for('x', ProbeUrl => 'http://127.0.0.1:1/'))->{status}, 'Failed', 'unreachable');
is(NitcWifi::probe(config_for('x', ProbeUrl => "$base/fallback/splash?generate_204"))->{status}, 'Captive', 'a page instead of 204 is captive');

reset_portal();
is(NitcWifi::find_portal([ 'http://nitc.ac.in.evil.com/', "$base/online/", "$base/pfsense/" ], $private), "$base$scenario{pfsense}", 'portal discovery');
my $refused = NitcWifi::portal_login("$base$scenario{pfsense}", $USER, $PASS, config_for('pfsense'), $strict);
like($refused->{message}, qr/not allowed/, 'login refuses a host outside the allowlist');
is(NitcWifi::probe(config_for('pfsense'))->{status}, 'Captive', 'and sends nothing to it');

# --- Whole program against fake macOS commands -----------------------------

my $fake = "$home/fake";
mkdir $fake;
my $loopback = $^O eq 'darwin' ? 'lo0' : 'lo';
my %fake = (
    networksetup => <<"SH",
echo "networksetup \$*" >> "$fake/calls"
case "\$1" in
  -listallhardwareports) printf 'Hardware Port: Ethernet\\nDevice: en9\\nEthernet Address: 1\\n\\nHardware Port: Wi-Fi\\nDevice: $loopback\\nEthernet Address: 2\\n' ;;
  -listpreferredwirelessnetworks) echo "Preferred networks:"; sed 's/^/	/' "$fake/networks" 2>/dev/null ;;
  -addpreferredwirelessnetworkatindex) echo "\$3" >> "$fake/networks" ;;
  -removepreferredwirelessnetwork) : > "$fake/networks" ;;
  -getairportnetwork) echo "You are not associated with an AirPort network." ;;
esac
SH
    ipconfig => <<"SH",
case "\$1" in
  getifaddr) [ -f "$fake/ssid" ] && echo 172.20.1.2 ;;
  getsummary) printf '  BSSID : <redacted>\\n  SSID : %s\\n' "\$(cat "$fake/ssid")" ;;
  *) exit 1 ;;
esac
SH
    security => <<"SH",
echo "security \$*" >> "$fake/calls"
case "\$1" in
  -i) sed 's/.* -w //' > "$fake/secret" ;;
  find-generic-password) cat "$fake/secret" 2>/dev/null || exit 44 ;;
  delete-generic-password) rm -f "$fake/secret" ;;
esac
SH
    launchctl => qq{echo "launchctl \$*" >> "$fake/calls"\n},
);
for my $name (keys %fake) {
    spew("$fake/$name", "#!/bin/sh\n$fake{$name}");
    chmod 0755, "$fake/$name";
    $NitcWifi::CMD{$name} = "$fake/$name";
}
sub spew { open my $fh, '>', $_[0] or die "$_[0]: $!"; print {$fh} $_[1]; close $fh }
sub slurp { open my $fh, '<', $_[0] or return ''; local $/; my $text = <$fh>; return $text }
sub program {
    my $output = '';
    open my $real, '>&', \*STDOUT or die;
    my $file = "$home/output";
    open STDOUT, '>', $file or die;
    my $code = NitcWifi::main(@_);
    open STDOUT, '>&', $real or die;
    return ($code, slurp($file));
}

SKIP: {
    skip 'the program refuses to run as root', 1 if $> == 0;

    my @answers = ($USER, $PASS);
    no warnings 'redefine';
    local *NitcWifi::ask = sub { die 'unexpected question' unless @answers; shift @answers };
    local $NitcWifi::DEFAULTS{ProbeUrl} = "$base/pfsense/generate_204";
    local $NitcWifi::DEFAULTS{ProbeIpUrl} = 'http://127.0.0.1:1/';
    reset_portal();

    my ($code, $text) = program('install', '--poll-seconds', '90', '--portal-url', "$base/pfsense/");
    is($code, 0, 'install') or diag $text;
    like($text, qr/waiting for MBH2_WiFi/, 'install: not on Wi-Fi yet');
    my $calls = slurp("$fake/calls");
    like($calls, qr/-addpreferredwirelessnetworkatindex $loopback MBH2_WiFi 0 OPEN/, 'install: network added');
    like($calls, qr/launchctl bootstrap gui\/$< /, 'install: background check started');
    unlike($calls . $text, qr/S3cret|@{[ unpack 'H*', 'S3cret' ]}/, 'install: password not on a command line or the screen');
    like(slurp($NitcWifi::PLIST), qr{<integer>90</integer>}, 'install: interval');
    is((stat "$NitcWifi::DIR/config.json")[2] & 077, 0, 'install: files are private');

    my $run = sub { my ($ssid) = @_; spew("$fake/ssid", $ssid); return join ' ', program('run') };
    is($run->('Cafe'), "0 NITC WiFi: waiting for MBH2_WiFi (current: Cafe).\n", 'run: other network');
    is($run->('MBH2_WiFi'), "0 NITC WiFi: signed in to MBH2_WiFi.\n", 'run: signs in');
    is($run->('MBH2_WiFi'), "0 NITC WiFi: online on MBH2_WiFi.\n", 'run: already online');

    reset_portal();
    like($run->('<redacted>'), qr/^0 NITC WiFi: signed in to Wi-Fi \(macOS hides/, 'run: hidden name, configured portal');

    reset_portal();
    # 127.0.0.1 stands in for a portal address.
    my @known = @NitcWifi::NITC_PORTALS;
    is("@known", '172.20.28.1 10.255.255.1', 'known NITC portals');
    my $config = NitcWifi::read_json("$NitcWifi::DIR/config.json");
    NitcWifi::write_json("$NitcWifi::DIR/config.json", { %$config, PortalUrl => 'http://localhost:1/' });
    unlink "$NitcWifi::DIR/state.json";
    like($run->('<redacted>'), qr/^0 .*127\.0\.0\.1 is not one this app trusts; nothing was sent/, 'run: hidden name, someone else\'s portal');
    {
        local @NitcWifi::NITC_PORTALS = ('127.0.0.1');
        like($run->('<redacted>'), qr/^0 .*signed in/, 'run: hidden name, known NITC portal');
        reset_portal();
    }
    {
        local *NitcWifi::in_terminal = sub { 1 };
        @answers = ('');
        like($run->('<redacted>'), qr/not one this app trusts/, 'run: unknown portal, not trusted by default');
        @answers = ('y');
        like($run->('<redacted>'), qr/signed in/, 'run: unknown portal, trusted when the user says so');
        reset_portal();
        like($run->('<redacted>'), qr/signed in/, 'run: and stays trusted');
        reset_portal();
        NitcWifi::write_json("$NitcWifi::DIR/config.json", { %$config, PortalUrl => 'http://localhost:1/' });
    }
    if ($real_pin ne '') {
        my ($probe, $calls) = (\&NitcWifi::probe, 0);
        local *NitcWifi::probe = sub {
            return { status => 'Captive', portal => "$real/fortigate/fgtauth?0a0b1c2d", reason => 'test' } if !$calls++;
            return $probe->(config_for('fortigate'));
        };
        like($run->('MBH2_WiFi'), qr/signed in/, 'run: HTTPS portal');
        is(NitcWifi::read_json("$NitcWifi::DIR/config.json")->{Certificates}{'127.0.0.1'}, $real_pin, 'run: certificate is remembered');
        reset_portal();
        $calls = 0;
        like($run->('<redacted>'), qr/signed in/, 'run: HTTPS portal again, with a hidden name');
        reset_portal();
    }
    {
        # Certificate remembered: everything but that portal is off limits.
        local @NitcWifi::NITC_PORTALS = ('127.0.0.1');
        NitcWifi::update_config(sub { $_[0]{Certificates} = { '10.9.9.9' => 'sha256//x' } });
        like($run->('<redacted>'), qr/not one this app trusts/, 'run: other known portals are refused once a certificate is remembered');
        NitcWifi::update_config(sub { $_[0]{Certificates} = { '127.0.0.1' => 'sha256//x' } });
        like($run->('<redacted>'), qr/^1 .*Password not sent/, 'run: portal that dropped HTTPS is refused');
        local *NitcWifi::in_terminal = sub { 1 };
        @answers = ('y');
        like($run->('<redacted>'), qr/signed in/, 'run: changed portal, accepted by the user');
        reset_portal();
        NitcWifi::write_json("$NitcWifi::DIR/config.json", { %$config, PortalUrl => 'http://localhost:1/' });
    }
    is($run->('MBH2_WiFi'), "0 NITC WiFi: signed in to MBH2_WiFi.\n", 'run: same portal is fine on the NITC network');

    ($code, $text) = program('status');
    like($text, qr/Saved login:\s+$USER\n/, 'status');
    unlike($text . slurp("$NitcWifi::DIR/nitc-wifi.log") . slurp("$NitcWifi::DIR/state.json"), qr/S3cret/, 'password not in status, log or state');

    reset_portal();
    NitcWifi::save_credentials($USER, 'wrong');
    is($run->('MBH2_WiFi'), "1 NITC WiFi: login failed: Portal rejected the credentials.\n", 'run: wrong password');
    $run->('MBH2_WiFi');
    is(scalar(() = slurp("$NitcWifi::DIR/nitc-wifi.log") =~ /Login failed: Portal rejected/g), 1, 'run: repeated failure is logged once');

    @answers = ('y');
    ($code, $text) = program('install', '--portal-url', "$base/pfsense/");
    is($code, 0, 'install again: keeps the login');
    is(NitcWifi::read_json("$NitcWifi::DIR/config.json")->{PollSeconds}, 90, 'install again: keeps settings');
    is((program('install', '--portal-url', 'http://evil.com/'))[0], 1, 'install: refuses a public portal');

    ($code, $text) = program('uninstall');
    is($code, 0, 'uninstall') or diag $text;
    ok(!-e $NitcWifi::DIR && !-e $NitcWifi::PLIST && !-e "$fake/secret", 'uninstall: nothing left');
    like(slurp("$fake/calls"), qr/-removepreferredwirelessnetwork $loopback MBH2_WiFi/, 'uninstall: network removed');
}

done_testing();
