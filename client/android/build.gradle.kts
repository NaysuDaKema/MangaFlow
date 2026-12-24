// Root Gradle build for the MangaFlow Android client.
//
// The build directory is relocated to `client/build` (one level above
// `android/`) so Flutter tools and the platform projects agree on where
// artifacts live.

allprojects {
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.buildDir = File("../build")

subprojects {
    project.buildDir = File("${rootProject.buildDir}/${project.name}")
}

subprojects {
    project.evaluationDependsOn(":app")
}

tasks.register<Delete>("clean") {
    delete(rootProject.buildDir)
}
