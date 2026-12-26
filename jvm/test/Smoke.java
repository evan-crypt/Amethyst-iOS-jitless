import java.io.*;
import java.net.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.stream.*;

public class Smoke {
    static void check(String name, boolean ok) {
        System.out.println((ok ? "ok   " : "FAIL ") + name);
        if (!ok) System.exit(1);
    }

    static int depth(int n) {
        return depth(n + 1) + 1;
    }

    static void testSocket() throws Exception {
        ServerSocket server = new ServerSocket(0, 5, InetAddress.getLoopbackAddress());
        Socket client = new Socket(server.getInetAddress(), server.getLocalPort());
        server.accept().close();
        server.close();
        boolean failed = false;
        try {
            for (int i = 0; i < 100; i++) {
                client.getOutputStream().write(new byte[65536]);
            }
        } catch (IOException e) {
            failed = true;
        }
        check("broken pipe", failed);
    }

    static void testRecorder() {
        String state;
        try {
            Class<?> cls = Class.forName("jdk.jfr.FlightRecorder");
            state = "" + cls.getMethod("isAvailable").invoke(null);
        } catch (ClassNotFoundException e) {
            state = "false";
        } catch (Throwable t) {
            state = t.toString();
        }
        check("recorder is off: " + state, state.equals("false"));
    }

    interface Shape {
        int area();
    }

    static class Box implements Shape {
        int w, h;
        Box(int w, int h) { this.w = w; this.h = h; }
        public int area() { return w * h; }
    }

    static long mix() {
        Shape[] shapes = new Shape[256];
        for (int i = 0; i < shapes.length; i++) shapes[i] = new Box(i, 3);
        Map<Integer, Shape> map = new HashMap<>();
        long sum = 0;
        for (int i = 0; i < 3_000_000; i++) {
            Shape shape = shapes[i & 255];
            sum += shape.area();
            ((Box) shape).w ^= 1;
            if ((i & 15) == 0) map.put(i & 1023, shape);
        }
        return sum + map.size();
    }

    public static void main(String[] args) throws Exception {
        String vm = System.getProperty("java.vm.name");
        System.out.println(System.getProperty("java.version") + " " + vm);

        check("lambda", IntStream.range(0, 1000).mapToObj(i -> "" + i)
            .collect(Collectors.joining()).length() == 2890);

        List<byte[]> keep = new ArrayList<>();
        for (int i = 0; i < 20000; i++) {
            byte[] block = new byte[16384];
            if (i % 200 == 0) keep.add(block);
        }
        check("gc", keep.size() == 100);

        ExecutorService pool = Executors.newFixedThreadPool(8);
        List<Future<Integer>> jobs = new ArrayList<>();
        for (int i = 0; i < 64; i++) {
            int seed = i;
            jobs.add(pool.submit(() -> new Random(seed).ints(5000).sorted().toArray().length));
        }
        int total = 0;
        for (Future<Integer> job : jobs) total += job.get();
        pool.shutdown();
        check("threads", total == 64 * 5000);

        boolean overflow = false;
        try {
            depth(0);
        } catch (StackOverflowError e) {
            overflow = true;
        }
        check("stack overflow", overflow);

        boolean npe = false;
        try {
            ((String) (args.length > 99 ? "" : null)).length();
        } catch (NullPointerException e) {
            npe = true;
        }
        check("null check", npe);

        check("math", Math.abs(Math.sin(1) - 0.8414709848078965) < 1e-15);
        testSocket();
        if (vm.contains("Zero")) testRecorder();

        long start = System.nanoTime();
        long sum = 0;
        for (int i = 0; i < 100_000_000; i++) sum += i ^ (sum >> 3);
        System.out.println("loop: " + (System.nanoTime() - start) / 1000000 + " ms " + sum);
        start = System.nanoTime();
        sum = mix();
        System.out.println("mix: " + (System.nanoTime() - start) / 1000000 + " ms " + sum);
        System.out.println("PASSED " + (vm.contains("Zero") ? "zero" : "jit"));

        if (Boolean.getBoolean("hold")) {
            String name = java.lang.management.ManagementFactory.getRuntimeMXBean().getName();
            System.out.println("HOLD " + name.split("@")[0]);
            Thread.sleep(120000);
        }
    }
}
