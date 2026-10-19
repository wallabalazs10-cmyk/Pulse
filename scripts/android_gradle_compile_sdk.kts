// pulse: raise every Android library module to compileSdk 36 at least.
//
// Inserted into android/build.gradle.kts by scripts/bootstrap_client.sh, before
// the block that calls evaluationDependsOn. The android/ folder is generated and
// not committed, so this file is the reviewable source of truth.
//
// Some plugins (file_picker 8.x) still compile against Android API 34, while
// their transitive dependencies (flutter_plugin_android_lifecycle) require 36+,
// and the release build stops at :checkReleaseAarMetadata. The first line of
// this file is also the marker that tells the bootstrap it is already applied.
subprojects {
    afterEvaluate {
        if (plugins.hasPlugin("com.android.library")) {
            extensions.findByName("android")?.withGroovyBuilder {
                val current =
                    getProperty("compileSdkVersion")
                        ?.toString()
                        ?.removePrefix("android-")
                        ?.toIntOrNull()
                if (current == null || current < 36) {
                    "compileSdkVersion"(36)
                }
            }
        }
    }
}
