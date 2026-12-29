// Compatibility changes for AppCompatCallbacks, from AOSP 11's framework and libcore compat config
// (system/etc/compatconfig). A change with enableAfterTargetSdk N is disabled for apps targeting N or
// lower; disabled=true is always disabled.
package tinydroid;

final class Compat {
    private Compat() {}
    // id, enableAfterTargetSdk (-2: always disabled)
    private static final long[] CHANGES = {
        119147584L, 29L, 124107808L, 29L, 130595455L, 29L, 132649864L, -2L,
        132742131L, 29L, 135549675L, 29L, 136293963L, 29L, 142365358L, 29L,
        144027538L, 30L, 145147528L, 28L, 147340954L, 29L, 147600208L, 28L,
        147798919L, 29L, 148180766L, 29L, 148534348L, 29L, 148535736L, 29L,
        148963590L, 16L, 148964793L, 16L, 149994052L, 29L, 149997251L, 28L,
        150776642L, 29L, 150935354L, 29L, 150939131L, 29L, 151163173L, 29L,
        159047832L, 29L
    };
    static long[] disabled(int targetSdk) {
        long[] t = new long[CHANGES.length];
        int n = 0;
        for (int i = 0; i < CHANGES.length; i += 2) {
            long after = CHANGES[i + 1];
            if (after == -2 || targetSdk <= after) t[n++] = CHANGES[i];
        }
        return java.util.Arrays.copyOf(t, n);
    }
}
