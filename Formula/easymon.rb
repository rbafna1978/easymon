class Easymon < Formula
  desc "A system monitor for humans"
  homepage "https://github.com/rbafna1978/easymon"
  url "https://github.com/rbafna1978/easymon/archive/refs/tags/v1.0.0.tar.gz"
  sha256 "SHA256_PLACEHOLDER"
  license "MIT"

  depends_on "python3"

  def install
    python3 = Formula["python3"].opt_bin/"python3"

    # Install psutil into an isolated libexec path.
    system python3, "-m", "pip", "install", "--no-deps", "--target", libexec, "psutil>=5.9.0"

    # Install easymon entry script.
    libexec.install "easymon.py"

    # Wrapper executable.
    (bin/"easymon").write <<~EOS
      #!/bin/bash
      export PYTHONPATH="#{libexec}:$PYTHONPATH"
      exec "#{python3}" "#{libexec}/easymon.py" "$@"
    EOS
  end
end
