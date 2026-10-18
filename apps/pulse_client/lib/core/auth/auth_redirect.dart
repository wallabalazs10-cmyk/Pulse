/// Where the e-mail confirmation link sends the person back to.
///
/// A custom scheme that only Pulse registers (see
/// scripts/android_manifest_deeplink.xml). The same address must be listed
/// under Authentication > URL Configuration > Redirect URLs in the Supabase
/// project, as `pulseapp://auth-callback/**`; an address that is not on that
/// list is ignored and the link falls back to the project's Site URL.
const String authRedirectUrl = 'pulseapp://auth-callback/';
