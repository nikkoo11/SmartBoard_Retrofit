import 'package:material_ui/material_ui.dart';

import 'teacher_auth.dart';
import 'teacher_session.dart';
import 'controller.dart';
import 'secure_health.dart';

void main() => runApp(const App());
const navy = Color(0xff11253f), blue = Color(0xff305982);

class App extends StatefulWidget {
  const App({super.key, this.controller, this.auth});
  final Controller? controller;
  final TeacherAuth? auth;
  @override
  State<App> createState() => _AppState();
}

class _AppState extends State<App> with WidgetsBindingObserver {
  late final auth = widget.auth ?? TeacherAuth();
  final username = TextEditingController(), password = TextEditingController();
  final form = GlobalKey<FormState>();
  final scroll = ScrollController();
  bool hidden = true, background = false;
  int healthRequest = 0;
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      setState(() => background = false);
      if (auth.phase == Phase.teacher) recheck();
    } else if (state == AppLifecycleState.inactive) {
      // Hide protected content before Flutter stops scheduling frames.
      setState(() {
        hidden = true;
        background =
            auth.phase == Phase.teacher || auth.phase == Phase.verifying;
      });
    } else if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.hidden) {
      password.clear();
      setState(() {
        hidden = true;
        background = true;
      });
      if (auth.phase == Phase.signingIn) auth.signOut();
    }
  }

  Future<void> recheck() async {
    await auth.resume();
    if (mounted) updateHealth();
  }

  void updateHealth() {
    final error = auth.message ?? '';
    setState(() {
      if (auth.teacher != null) {
        health = 'Verified';
      } else if (error.startsWith(AuthProblem.certificate.message)) {
        health = 'TLS verification failed';
      } else if (error.startsWith(AuthProblem.network.message)) {
        health = 'Unreachable';
      } else {
        health = 'Not verified';
      }
    });
  }

  Future<void> submit() async {
    if (auth.phase != Phase.signedOut || !form.currentState!.validate()) return;
    FocusManager.instance.primaryFocus?.unfocus();
    healthRequest++;
    setState(() {
      hidden = true;
      checking = false;
      health = 'Checking…';
    });
    final pending = auth.signIn(username.text, password.text);
    password.clear();
    await pending;
    if (!mounted) return;
    if (auth.teacher != null) username.clear();
    updateHealth();
    scroll.jumpTo(0);
  }

  Widget classCard(AssignedClass course) {
    final selected = course.id == auth.selectedId;
    final details = [
      course.code,
      if (course.section.isNotEmpty) 'Section ${course.section}',
      if (course.yearLevel.isNotEmpty) course.yearLevel,
    ].join(' · ');
    return Padding(
      padding: const EdgeInsets.only(top: 10),
      child: Semantics(
        selected: selected,
        button: true,
        child: Material(
          color: selected ? const Color(0xffe5eef8) : Colors.white,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(12),
            side: BorderSide(
              color: selected ? blue : const Color(0xffcbd5e1),
              width: selected ? 2 : 1,
            ),
          ),
          child: InkWell(
            borderRadius: BorderRadius.circular(12),
            onTap: () => auth.selectClass(course.id),
            child: Padding(
              padding: const EdgeInsets.all(16),
              child: Row(
                children: [
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          course.name,
                          style: const TextStyle(
                            fontWeight: FontWeight.w600,
                            fontSize: 17,
                          ),
                        ),
                        const SizedBox(height: 4),
                        Text(details, style: const TextStyle(color: blue)),
                        if (selected)
                          const Text(
                            'Selected',
                            style: TextStyle(
                              color: navy,
                              fontWeight: FontWeight.bold,
                            ),
                          ),
                      ],
                    ),
                  ),
                  const SizedBox(width: 10),
                  Icon(
                    selected
                        ? Icons.check_circle
                        : Icons.radio_button_unchecked,
                    color: blue,
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget account() {
    final teacher = auth.teacher;
    if (background) return const SizedBox.shrink();
    if (teacher != null) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            teacher.name,
            style: const TextStyle(fontSize: 22, fontWeight: FontWeight.bold),
          ),
          const Text('Approved teacher', style: TextStyle(color: blue)),
          const SizedBox(height: 16),
          OutlinedButton(
            onPressed: auth.signOut,
            child: const Text('Sign out'),
          ),
          const Divider(height: 32),
          Row(
            children: [
              const Expanded(
                child: Text(
                  'My Classes',
                  style: TextStyle(fontSize: 20, fontWeight: FontWeight.bold),
                ),
              ),
              IconButton(
                tooltip: 'Refresh classes',
                onPressed: auth.loadingClasses ? null : auth.refreshClasses,
                icon: const Icon(Icons.refresh, color: blue),
              ),
            ],
          ),
          if (auth.loadingClasses) ...[
            const LinearProgressIndicator(),
            const Text('Loading classes…'),
          ] else if (auth.classError case final error?) ...[
            Semantics(
              liveRegion: true,
              child: Text(
                error,
                style: const TextStyle(color: Color(0xff972626)),
              ),
            ),
            OutlinedButton(
              onPressed: auth.refreshClasses,
              child: const Text('Retry classes'),
            ),
          ] else if (auth.classes.isEmpty)
            const Text('No classes are assigned to you yet.')
          else ...[
            const Text('Select one class. This won’t start a lesson.'),
            for (final course in auth.classes) classCard(course),
          ],
        ],
      );
    }
    if (auth.phase != Phase.signedOut) {
      return Column(
        children: [
          const LinearProgressIndicator(),
          const SizedBox(height: 12),
          Text(switch (auth.phase) {
            Phase.signingIn => 'Signing in…',
            Phase.signingOut => 'Signing out…',
            _ => 'Checking session…',
          }),
        ],
      );
    }
    return Form(
      key: form,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(
            'Teacher sign-in',
            style: TextStyle(fontSize: 21, fontWeight: FontWeight.w600),
          ),
          const SizedBox(height: 18),
          TextFormField(
            controller: username,
            autocorrect: false,
            enableSuggestions: false,
            autofillHints: null,
            textInputAction: TextInputAction.next,
            decoration: const InputDecoration(labelText: 'Username or email'),
            validator: (v) => v == null || v.trim().isEmpty
                ? 'Enter your username or email.'
                : null,
          ),
          const SizedBox(height: 16),
          TextFormField(
            controller: password,
            obscureText: hidden,
            autocorrect: false,
            enableSuggestions: false,
            autofillHints: null,
            enableIMEPersonalizedLearning: false,
            textInputAction: TextInputAction.done,
            onFieldSubmitted: (_) => submit(),
            validator: (v) =>
                v == null || v.isEmpty ? 'Enter your password.' : null,
            decoration: InputDecoration(
              labelText: 'Password',
              suffixIcon: IconButton(
                tooltip: hidden ? 'Show password' : 'Hide password',
                onPressed: () => setState(() => hidden = !hidden),
                icon: Icon(
                  hidden
                      ? Icons.visibility_outlined
                      : Icons.visibility_off_outlined,
                ),
              ),
            ),
          ),
          if (auth.message case final error?)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: Semantics(
                liveRegion: true,
                child: Text(
                  error,
                  style: const TextStyle(color: Color(0xff972626)),
                ),
              ),
            ),
          const SizedBox(height: 18),
          FilledButton(onPressed: submit, child: const Text('Sign in')),
        ],
      ),
    );
  }

  late final c = widget.controller ?? Controller();
  String health = 'Not checked';
  bool checking = false;

  Future<void> checkHealth() async {
    if (checking) return;
    final id = ++healthRequest;
    setState(() {
      checking = true;
      health = 'Checking…';
    });
    final result = await checkSecureHealth();
    if (!mounted || id != healthRequest) return;
    setState(() {
      checking = false;
      health = result;
    });
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    auth.dispose();
    username.dispose();
    password.dispose();
    scroll.dispose();
    c.dispose();
    super.dispose();
  }

  Widget line(String key, String value) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 9),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(child: Text(key)),
        Expanded(
          child: Text(
            value,
            textAlign: TextAlign.end,
            style: const TextStyle(color: blue, fontWeight: FontWeight.w600),
          ),
        ),
      ],
    ),
  );
  String flag(bool? value) => value == null
      ? 'Not reported'
      : value
      ? 'Connected'
      : 'Offline';
  @override
  Widget build(BuildContext context) => MaterialApp(
    debugShowCheckedModeBanner: false,
    theme: ThemeData(
      colorScheme: ColorScheme.fromSeed(
        seedColor: blue,
        primary: blue,
        onSurface: navy,
      ),
      inputDecorationTheme: const InputDecorationTheme(
        border: OutlineInputBorder(),
        filled: true,
        fillColor: Colors.white,
      ),
      outlinedButtonTheme: OutlinedButtonThemeData(
        style: OutlinedButton.styleFrom(minimumSize: const Size(0, 48)),
      ),
      scaffoldBackgroundColor: const Color(0xfff8fafc),
      filledButtonTheme: FilledButtonThemeData(
        style: FilledButton.styleFrom(minimumSize: const Size(0, 52)),
      ),
    ),
    home: Scaffold(
      body: SafeArea(
        child: ListenableBuilder(
          listenable: Listenable.merge([c, auth]),
          builder: (context, _) => Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 560),
              child: SingleChildScrollView(
                controller: scroll,
                padding: const EdgeInsets.all(20),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    const Text(
                      'Whiteboard Retrofit',
                      style: TextStyle(
                        fontWeight: FontWeight.bold,
                        fontSize: 26,
                        color: navy,
                      ),
                    ),
                    const Text(
                      'Teacher Controller',
                      style: TextStyle(fontSize: 18, color: blue),
                    ),
                    const SizedBox(height: 20),
                    line('Phone HTTPS', health),
                    OutlinedButton(
                      onPressed: checking || auth.phase == Phase.signingIn
                          ? null
                          : checkHealth,
                      child: const Text('Check secure backend'),
                    ),
                    const SizedBox(height: 24),
                    account(),
                    const Divider(height: 40),
                    const Text(
                      'Bluetooth diagnostics',
                      style: TextStyle(
                        fontSize: 20,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                    const SizedBox(height: 8),
                    line('Bluetooth', c.phase),
                    line(
                      'Device communication',
                      c.pong != null
                          ? 'Pong verified'
                          : c.ready
                          ? (c.busy ? 'Waiting for pong' : 'Ping required')
                          : 'Not verified',
                    ),
                    line('ESP32 Wi-Fi', flag(c.pong?.wifi)),
                    line(
                      'Backend',
                      c.pong == null
                          ? 'Not reported'
                          : c.pong!.server
                          ? 'Reachable'
                          : 'Unreachable',
                    ),
                    line('Mobile commands', 'Disabled'),
                    if (c.peer != null) SelectableText(c.peer!),
                    if (c.error != null)
                      Padding(
                        padding: const EdgeInsets.symmetric(vertical: 12),
                        child: Text(
                          c.error!,
                          style: TextStyle(
                            color: Theme.of(context).colorScheme.error,
                          ),
                        ),
                      ),
                    const SizedBox(height: 12),
                    FilledButton(
                      onPressed: c.ready && !c.busy ? c.diagnose : null,
                      child: const Text('Diagnostic ping'),
                    ),
                    if (c.peer != null)
                      OutlinedButton(
                        onPressed: () => c.disconnect(),
                        child: const Text('Disconnect'),
                      ),
                    const Divider(height: 36),
                    const Text(
                      'Nearby devices',
                      style: TextStyle(
                        fontSize: 20,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                    const Text(
                      'Service matches only. Check the device before pairing.',
                    ),
                    const SizedBox(height: 12),
                    FilledButton(
                      onPressed: !c.busy && c.peer == null ? c.scan : null,
                      child: Text(
                        c.error == null ? 'Scan for devices' : 'Retry scan',
                      ),
                    ),
                    for (final e in c.devices.entries)
                      ListTile(
                        contentPadding: EdgeInsets.zero,
                        title: Text(e.value),
                        subtitle: Text(e.key),
                        trailing: TextButton(
                          onPressed: c.busy || c.peer != null
                              ? null
                              : () => c.connect(e.key),
                          child: const Text('Connect'),
                        ),
                      ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    ),
  );
}
